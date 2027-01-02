#!/usr/bin/env python3
"""BLUE FISH PRIME API license system for the candle viewer.

Buyer API keys with expiry, revoke/reactivate, renew, per-minute and
per-day request limits, and an admin dashboard to manage them.

Security model
--------------
* Keys look like ``bfp_live_<random>`` and are shown to the admin exactly
  once, at creation. Only the SHA-256 hash is stored, so a database leak
  does not leak usable keys.
* Admin access is a password from the ``LICENSE_ADMIN_PASSWORD``
  environment variable (never in code/GitHub). Login sets a signed,
  HttpOnly cookie. Admin mutations require a CSRF token.
* The whole system is OFF until ``LICENSE_ADMIN_PASSWORD`` is set, so
  deploying this code alone never locks anyone out. Set the env vars in
  Coolify first, then redeploy:

      LICENSE_ADMIN_PASSWORD=<password Saiful chooses in Coolify>
      LICENSE_DATABASE_URL=<writable Postgres URL>   # preferred, persistent
      # ...or a persistent volume mounted at /data plus:
      LICENSE_DB_PATH=/data/licenses.db              # SQLite fallback

  Without either, keys fall back to a local SQLite file that a redeploy
  can wipe — the admin page warns about that. The viewer's own
  DATABASE_URL user is read-only (viewer_ro), so it cannot hold keys.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    DHAKA = ZoneInfo("Asia/Dhaka")
except Exception:  # pragma: no cover
    DHAKA = timezone(timedelta(hours=6))
UTC = timezone.utc

KEY_PREFIX = "bfp_live_"
ADMIN_COOKIE = "bfp_admin"
KEY_COOKIE = "bfp_api_key"
ADMIN_SESSION_SECONDS = 12 * 3600

_COLUMNS = (
    "id", "buyer", "key_hash", "key_prefix", "plan_days", "created_at",
    "expires_at", "revoked", "rate_per_min", "daily_limit",
    "requests_today", "requests_day", "total_requests", "last_used_at",
)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _parse_iso(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.strip().encode()).hexdigest()


def admin_password() -> str:
    return os.environ.get("LICENSE_ADMIN_PASSWORD", "").strip()


def license_enabled() -> bool:
    return bool(admin_password())


def storage_is_persistent() -> bool:
    if os.environ.get("LICENSE_DATABASE_URL", "").strip():
        return True
    path = os.environ.get("LICENSE_DB_PATH", "").strip()
    return bool(path) and os.path.isabs(path)


class LicenseStore:
    """Postgres when LICENSE_DATABASE_URL is set, else SQLite file."""

    def __init__(self, db_path=None, database_url=None):
        self.database_url = (
            database_url if database_url is not None
            else os.environ.get("LICENSE_DATABASE_URL", "").strip())
        self.db_path = (
            db_path if db_path is not None
            else os.environ.get("LICENSE_DB_PATH", "").strip()
            or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "licenses.db"))
        self._lock = threading.RLock()
        self._minute_hits = defaultdict(deque)  # key_id -> timestamps
        self._init_db()

    # -- low level -----------------------------------------------------
    def _connect(self):
        if self.database_url:
            import psycopg2
            return psycopg2.connect(self.database_url)
        parent = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    @property
    def _ph(self):
        return "%s" if self.database_url else "?"

    @staticmethod
    def _run(conn, sql, params=()):
        # psycopg2 connections have no .execute() shortcut (sqlite3 does);
        # always go through a cursor so both backends work.
        cur = conn.cursor()
        cur.execute(sql, params)
        return cur

    def _init_db(self):
        id_type = "SERIAL PRIMARY KEY" if self.database_url \
            else "INTEGER PRIMARY KEY AUTOINCREMENT"
        with self._lock:
            conn = self._connect()
            try:
                cur = self._run(
                    conn,
                    f"""CREATE TABLE IF NOT EXISTS api_licenses (
                        id {id_type},
                        buyer TEXT NOT NULL,
                        key_hash TEXT NOT NULL UNIQUE,
                        key_prefix TEXT NOT NULL,
                        plan_days INTEGER NOT NULL DEFAULT 30,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        revoked INTEGER NOT NULL DEFAULT 0,
                        rate_per_min INTEGER NOT NULL DEFAULT 60,
                        daily_limit INTEGER NOT NULL DEFAULT 10000,
                        requests_today INTEGER NOT NULL DEFAULT 0,
                        requests_day TEXT NOT NULL DEFAULT '',
                        total_requests INTEGER NOT NULL DEFAULT 0,
                        last_used_at TEXT
                    )""")
                cur.close()
                conn.commit()
            finally:
                conn.close()

    def _rows(self, sql, params=()):
        with self._lock:
            conn = self._connect()
            try:
                cur = self._run(conn, sql, params)
                try:
                    cols = [d[0] for d in cur.description]
                    return [dict(zip(cols, row)) for row in cur.fetchall()]
                finally:
                    cur.close()
            finally:
                conn.close()

    def _exec(self, sql, params=()):
        with self._lock:
            conn = self._connect()
            try:
                cur = self._run(conn, sql, params)
                try:
                    rowcount = cur.rowcount
                finally:
                    cur.close()
                conn.commit()
                return rowcount
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    # -- CRUD ----------------------------------------------------------
    def create_key(self, buyer, days=30, rate_per_min=60, daily_limit=10000):
        buyer = str(buyer or "").strip()[:80] or "Buyer"
        days = max(1, min(3650, int(days)))
        rate_per_min = max(1, min(100000, int(rate_per_min)))
        daily_limit = max(1, min(100000000, int(daily_limit)))
        raw = KEY_PREFIX + secrets.token_urlsafe(24)
        now = _now()
        expires = now + timedelta(days=days)
        ph = self._ph
        self._exec(
            f"""INSERT INTO api_licenses
                (buyer, key_hash, key_prefix, plan_days, created_at,
                 expires_at, revoked, rate_per_min, daily_limit)
                VALUES ({ph},{ph},{ph},{ph},{ph},{ph},0,{ph},{ph})""",
            (buyer, hash_key(raw), raw[:len(KEY_PREFIX) + 3], days,
             _iso(now), _iso(expires), rate_per_min, daily_limit))
        row = self._by_hash(hash_key(raw))
        return raw, row

    def _by_hash(self, key_hash):
        rows = self._rows(
            f"SELECT {','.join(_COLUMNS)} FROM api_licenses "
            f"WHERE key_hash={self._ph}", (key_hash,))
        return rows[0] if rows else None

    def get(self, key_id):
        rows = self._rows(
            f"SELECT {','.join(_COLUMNS)} FROM api_licenses "
            f"WHERE id={self._ph}", (int(key_id),))
        return rows[0] if rows else None

    def list_keys(self):
        return self._rows(
            f"SELECT {','.join(_COLUMNS)} FROM api_licenses ORDER BY id DESC")

    def renew(self, key_id, days):
        row = self.get(key_id)
        if not row:
            return None
        days = max(1, min(3650, int(days)))
        base = max(_now(), _parse_iso(row["expires_at"]) or _now())
        expires = base + timedelta(days=days)
        ph = self._ph
        self._exec(
            f"UPDATE api_licenses SET expires_at={ph}, plan_days={ph}, "
            f"revoked=0 WHERE id={ph}",
            (_iso(expires), days, int(key_id)))
        return self.get(key_id)

    def set_revoked(self, key_id, revoked=True):
        self._exec(
            f"UPDATE api_licenses SET revoked={self._ph} WHERE id={self._ph}",
            (1 if revoked else 0, int(key_id)))
        return self.get(key_id)

    def set_limits(self, key_id, rate_per_min, daily_limit):
        self._exec(
            f"UPDATE api_licenses SET rate_per_min={self._ph}, "
            f"daily_limit={self._ph} WHERE id={self._ph}",
            (max(1, int(rate_per_min)), max(1, int(daily_limit)),
             int(key_id)))
        return self.get(key_id)

    # -- auth + limits ---------------------------------------------------
    @staticmethod
    def status_of(row, now=None):
        if row.get("revoked"):
            return "Revoked"
        expires = _parse_iso(row.get("expires_at"))
        now = now or _now()
        if not expires or expires <= now:
            return "Expired"
        if expires - now <= timedelta(days=7):
            return "Expiring"
        return "Active"

    def authenticate(self, raw_key, count_request=True):
        """Return (row, error_dict). error_dict None means allowed."""
        raw_key = str(raw_key or "").strip()
        if not raw_key:
            return None, {"error": "api_key_required",
                          "message": "API key required. Send X-API-Key header."}
        row = self._by_hash(hash_key(raw_key))
        if not row:
            return None, {"error": "invalid_api_key",
                          "message": "Invalid API key."}
        status = self.status_of(row)
        if status == "Revoked":
            return row, {"error": "api_key_revoked",
                         "message": "This API key has been revoked."}
        if status == "Expired":
            return row, {"error": "api_key_expired",
                         "message": "This API key has expired. "
                                    "Contact @LittleMatrix to renew."}
        if not count_request:
            return row, None
        # Per-minute sliding window (single container; resets on restart,
        # which only ever loosens the limit briefly).
        now_ts = time.time()
        with self._lock:
            hits = self._minute_hits[row["id"]]
            while hits and hits[0] <= now_ts - 60:
                hits.popleft()
            if len(hits) >= int(row["rate_per_min"]):
                return row, {"error": "rate_limit_exceeded",
                             "message": "Too many requests. Slow down.",
                             "retry_after_seconds": 60}
            hits.append(now_ts)
        # Daily counter (Dhaka day), persisted.
        today = datetime.now(DHAKA).strftime("%Y-%m-%d")
        if row.get("requests_day") != today:
            row["requests_today"] = 0
        if int(row["requests_today"]) >= int(row["daily_limit"]):
            return row, {"error": "daily_limit_exceeded",
                         "message": "Daily request limit reached."}
        ph = self._ph
        self._exec(
            f"UPDATE api_licenses SET requests_today={ph}, "
            f"requests_day={ph}, total_requests=total_requests+1, "
            f"last_used_at={ph} WHERE id={ph}",
            (int(row["requests_today"]) + 1, today, _iso(_now()),
             row["id"]))
        row["requests_today"] = int(row["requests_today"]) + 1
        row["total_requests"] = int(row["total_requests"]) + 1
        return row, None

    def stats(self):
        rows = self.list_keys()
        today = datetime.now(DHAKA).strftime("%Y-%m-%d")
        return {
            "active": sum(1 for r in rows
                          if self.status_of(r) in ("Active", "Expiring")),
            "requests_today": sum(int(r["requests_today"]) for r in rows
                                  if r.get("requests_day") == today),
            "expiring": sum(1 for r in rows
                            if self.status_of(r) == "Expiring"),
            "revoked": sum(1 for r in rows if r.get("revoked")),
            "total": len(rows),
        }


_STORE = None
_STORE_LOCK = threading.Lock()


def get_store() -> LicenseStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = LicenseStore()
        return _STORE


# -- admin session cookie (signed, no server-side session table) ---------
def _sign(payload: str) -> str:
    secret = (os.environ.get("LICENSE_SECRET", "").strip()
              or admin_password()).encode()
    return hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()


def make_admin_cookie() -> str:
    payload = str(int(time.time()) + ADMIN_SESSION_SECONDS)
    return f"{payload}.{_sign(payload)}"


def valid_admin_cookie(value: str) -> bool:
    if not value or "." not in value:
        return False
    payload, sig = value.rsplit(".", 1)
    try:
        if int(payload) < int(time.time()):
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sig, _sign(payload))


def csrf_token(admin_cookie: str) -> str:
    return _sign("csrf:" + admin_cookie)[:32]


def public_row(row):
    expires = _parse_iso(row.get("expires_at"))
    return {
        "id": row["id"],
        "buyer": row["buyer"],
        "key": row["key_prefix"] + "••••••••",
        "plan_days": row["plan_days"],
        "expiry": expires.astimezone(DHAKA).strftime("%d %b %Y")
        if expires else "-",
        "expires_at": row.get("expires_at"),
        "status": LicenseStore.status_of(row),
        "rate_per_min": row["rate_per_min"],
        "daily_limit": row["daily_limit"],
        "requests_today": row["requests_today"],
        "total_requests": row["total_requests"],
        "last_used_at": row.get("last_used_at"),
    }


# -- pages ---------------------------------------------------------------
_CSS = """
*{box-sizing:border-box}body{margin:0;background:#05070a;color:#e8edf5;
font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:#4da3ff}.wrap{display:flex;min-height:100vh}
.side{width:250px;background:#0a0e14;border-right:1px solid #1b2432;
padding:28px 20px;display:flex;flex-direction:column;gap:8px}
.brand{display:flex;gap:12px;align-items:center;margin-bottom:34px}
.logo{width:52px;height:52px;border-radius:50%;background:#0b7bff;
display:flex;align-items:center;justify-content:center;font-weight:800}
.brand b{font-size:19px;letter-spacing:.4px}.brand span{display:block;
color:#8fa1b8;font-size:13px;font-weight:500}
.nav{padding:13px 16px;border-radius:10px;color:#aebdd2;text-decoration:none}
.nav.on{background:#0b7bff;color:#fff;font-weight:700}
.side .foot{margin-top:auto;color:#71829a;font-size:13px}
main{flex:1;padding:34px 38px;max-width:1280px}
h1{margin:0;font-size:36px}.sub{color:#8fa1b8;margin:8px 0 26px}
.top{display:flex;justify-content:space-between;align-items:start;gap:16px}
.btn{background:#0b7bff;color:#fff;border:0;border-radius:10px;
padding:13px 22px;font-weight:700;cursor:pointer;font-size:15px}
.btn.ghost{background:#141b27;color:#dbe6f5;border:1px solid #263449}
.btn.small{padding:7px 12px;font-size:13px;border-radius:8px}
.btn.danger{background:#3a1420;color:#ff7b8a;border:1px solid #5c1f30}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;margin-bottom:24px}
.card{background:#10151f;border:1px solid #1d2738;border-radius:16px;padding:20px}
.card .lab{color:#8fa1b8}.card .num{font-size:38px;font-weight:800;margin:6px 0}
.card .hint{color:#22c98d;font-size:13px}
.panel{background:#10151f;border:1px solid #1d2738;border-radius:16px;
padding:24px;margin-bottom:22px}
table{width:100%;border-collapse:collapse}th{color:#71829a;text-align:left;
font-size:12px;letter-spacing:1px;padding:12px 8px;border-bottom:1px solid #263449}
td{padding:15px 8px;border-bottom:1px solid #1b2432;vertical-align:middle}
.pill{display:inline-block;padding:5px 12px;border-radius:999px;font-weight:700;font-size:13px}
.Active{background:#06351f;color:#2ee6a8}.Expiring{background:#3a2a05;color:#ffb020}
.Revoked,.Expired{background:#3a1420;color:#ff7b8a}
input,select{background:#0a0f17;border:1px solid #263449;color:#e8edf5;
border-radius:9px;padding:11px 13px;font-size:14px}
form.create{display:grid;grid-template-columns:2fr 1fr 1fr 1fr auto;gap:12px}
label{font-size:12px;color:#8fa1b8;display:block;margin-bottom:6px}
.secure{background:#0a1a29;border:1px solid #14507e;border-radius:16px;padding:22px}
.warn{background:#3a2a05;border:1px solid #7a5a10;color:#ffd27a;
border-radius:12px;padding:14px 18px;margin-bottom:20px}
.keybox{background:#06351f;border:1px solid #0d6b41;border-radius:12px;
padding:16px 18px;margin-bottom:20px;word-break:break-all}
.center{max-width:430px;margin:9vh auto;padding:0 18px}
.center .panel{padding:30px}.center input{width:100%;margin-bottom:14px}
.center .btn{width:100%}.err{color:#ff7b8a;margin:0 0 14px}
@media(max-width:900px){.side{display:none}.cards{grid-template-columns:1fr 1fr}
form.create{grid-template-columns:1fr}main{padding:22px 16px}
table{font-size:13px}}
"""


def login_html(error=""):
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BLUE FISH PRIME API</title><style>{_CSS}</style></head><body>
<div class="center"><div class="brand"><div class="logo">BF</div>
<div><b>BLUE FISH</b><span>PRIME API</span></div></div>
<div class="panel"><h1 style="font-size:26px">API Access</h1>
<p class="sub">Enter your API key to open the candle viewer.</p>{err}
<form method="post" action="/login">
<label>API KEY</label><input name="api_key" placeholder="bfp_live_..." required>
<button class="btn" type="submit">Open Viewer</button></form>
<p class="sub" style="margin:20px 0 10px">Admin?</p>
<form method="post" action="/admin/login">
<label>ADMIN PASSWORD</label>
<input name="password" type="password" required>
<button class="btn ghost" type="submit">Admin Login</button></form>
</div><p class="sub">No key = no data &nbsp;•&nbsp; Contact: @LittleMatrix</p>
</div></body></html>"""


def admin_html(store, csrf, new_key=None):
    stats = store.stats()
    rows_html = []
    for row in store.list_keys():
        p = public_row(row)
        actions = (
            f'<button class="btn small ghost" onclick="act({p["id"]},'
            f'\'renew\')">Renew</button> ')
        if p["status"] == "Revoked":
            actions += (f'<button class="btn small ghost" '
                        f'onclick="act({p["id"]},\'reactivate\')">'
                        f'Reactivate</button>')
        else:
            actions += (f'<button class="btn small danger" '
                        f'onclick="act({p["id"]},\'revoke\')">Revoke</button>')
        rows_html.append(
            f'<tr><td>{html.escape(str(p["buyer"]))}</td>'
            f'<td>{html.escape(p["key"])}</td>'
            f'<td>{p["plan_days"]} Days</td><td>{p["expiry"]}</td>'
            f'<td>{p["requests_today"]:,}/{p["daily_limit"]:,}</td>'
            f'<td><span class="pill {p["status"]}">● {p["status"]}</span></td>'
            f'<td style="white-space:nowrap">{actions}</td></tr>')
    warn = "" if storage_is_persistent() else (
        '<div class="warn">Warning: license storage is not persistent yet. '
        'Set LICENSE_DATABASE_URL (writable Postgres) or mount a volume and '
        'set LICENSE_DB_PATH=/data/licenses.db in Coolify, or keys can be '
        'lost on redeploy.</div>')
    keybox = ""
    if new_key:
        keybox = (f'<div class="keybox"><b>New API key — copy it now, '
                  f'it will not be shown again:</b><br><br>'
                  f'<code>{html.escape(new_key)}</code></div>')
    body_rows = "".join(rows_html) or (
        '<tr><td colspan="7" style="color:#8fa1b8">No keys yet. '
        'Create the first buyer key above.</td></tr>')
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>API License System — BLUE FISH PRIME</title>
<style>{_CSS}</style></head><body><div class="wrap">
<aside class="side"><div class="brand"><div class="logo">BF</div>
<div><b>BLUE FISH</b><span>PRIME API</span></div></div>
<a class="nav" href="/">Overview</a>
<a class="nav on" href="/admin">API Keys</a>
<a class="nav" href="/admin">Licenses</a>
<a class="nav" href="/admin">Usage</a>
<a class="nav" href="/admin/logout">Logout</a>
<div class="foot">bluefishprime.my</div></aside>
<main><div class="top"><div><h1>API License System</h1>
<p class="sub">Manage buyer access, expiry and request limits</p></div>
<a href="#create"><button class="btn">+&nbsp; Create Key</button></a></div>
{warn}{keybox}
<div class="cards">
<div class="card"><div class="lab">Active Keys</div>
<div class="num">{stats['active']}</div><div class="hint">of {stats['total']} total</div></div>
<div class="card"><div class="lab">Requests Today</div>
<div class="num">{stats['requests_today']:,}</div><div class="hint">Dhaka day</div></div>
<div class="card"><div class="lab">Expiring Soon</div>
<div class="num">{stats['expiring']}</div><div class="hint">within 7 days</div></div>
<div class="card"><div class="lab">Blocked Keys</div>
<div class="num">{stats['revoked']}</div><div class="hint">revoked</div></div>
</div>
<div class="panel" id="create"><h2 style="margin-top:0">Create Key</h2>
<form class="create" method="post" action="/admin/keys">
<input type="hidden" name="csrf" value="{csrf}">
<div><label>BUYER NAME</label><input name="buyer" required
placeholder="Trader Rahim" style="width:100%"></div>
<div><label>DAYS</label><input name="days" type="number" value="30" min="1"></div>
<div><label>REQ / MIN</label><input name="rate_per_min" type="number"
value="60" min="1"></div>
<div><label>REQ / DAY</label><input name="daily_limit" type="number"
value="10000" min="1"></div>
<div><label>&nbsp;</label><button class="btn" type="submit">Create</button></div>
</form></div>
<div class="panel"><div class="top"><h2 style="margin:0">License Keys</h2>
<input id="search" placeholder="Search key..." oninput="filterRows()"></div>
<table><thead><tr><th>BUYER</th><th>API KEY</th><th>PLAN</th><th>EXPIRY</th>
<th>USED TODAY</th><th>STATUS</th><th></th></tr></thead>
<tbody id="rows">{body_rows}</tbody></table></div>
<div class="secure"><h2 style="margin-top:0">Secure Access</h2>
<p>No key = no data &nbsp;•&nbsp; Expiry auto-off &nbsp;•&nbsp;
Rate limit &nbsp;•&nbsp; Revoke anytime</p>
<p style="color:#8fa1b8">Buyers send the key as header
<code>X-API-Key: bfp_live_...</code> (or Authorization: Bearer).
Check a key: <code>GET /api/license/me</code></p></div>
</main></div><script>
const CSRF = {json.dumps(csrf)};
function filterRows() {{
  const q = document.getElementById('search').value.toLowerCase();
  document.querySelectorAll('#rows tr').forEach(tr => {{
    tr.style.display = tr.textContent.toLowerCase().includes(q) ? '' : 'none';
  }});
}}
async function act(id, action) {{
  let body = {{csrf: CSRF}};
  if (action === 'renew') {{
    const days = prompt('Renew for how many days?', '30');
    if (!days) return;
    body.days = parseInt(days, 10);
  }}
  if (action === 'revoke' && !confirm('Revoke this key now?')) return;
  const r = await fetch('/admin/keys/' + id + '/' + action, {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(body)}});
  if (r.ok) location.reload(); else alert('Failed: ' + (await r.text()));
}}
</script></body></html>"""
