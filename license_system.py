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

KEY_TYPES = ("private", "public")  # private = 1 IP only, public = many IP

# Browser-tab logo (favicon), same BF mark as the admin sidebar logo.
# Served as a data URI in every page head and at /favicon.ico so the
# tab shows the logo instead of the browser's generic globe icon.
FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
    "<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
    "<stop offset='0' stop-color='#10b981'/>"
    "<stop offset='1' stop-color='#06b6d4'/></linearGradient></defs>"
    "<rect width='64' height='64' rx='14' fill='url(#g)'/>"
    "<text x='32' y='43' font-family='Arial,sans-serif' font-size='26' "
    "font-weight='800' fill='#ffffff' text-anchor='middle'>BF</text></svg>")
FAVICON_LINK = (
    '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,'
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
    "%3Cdefs%3E%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E"
    "%3Cstop offset='0' stop-color='%2310b981'/%3E"
    "%3Cstop offset='1' stop-color='%2306b6d4'/%3E"
    "%3C/linearGradient%3E%3C/defs%3E"
    "%3Crect width='64' height='64' rx='14' fill='url(%23g)'/%3E"
    "%3Ctext x='32' y='43' font-family='Arial,sans-serif' font-size='26' "
    "font-weight='800' fill='%23ffffff' text-anchor='middle'%3EBF"
    "%3C/text%3E%3C/svg%3E\">")

_COLUMNS = (
    "id", "buyer", "key_hash", "key_prefix", "plan_days", "created_at",
    "expires_at", "revoked", "rate_per_min", "daily_limit",
    "requests_today", "requests_day", "total_requests", "last_used_at",
    "key_type", "bound_ip",
)


def normalize_key_type(value):
    value = str(value or "").strip().lower()
    return value if value in KEY_TYPES else "public"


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
                        last_used_at TEXT,
                        key_type TEXT NOT NULL DEFAULT 'public',
                        bound_ip TEXT NOT NULL DEFAULT ''
                    )""")
                cur.close()
                # Migrate a table created before key types existed.
                # Existing keys become 'public' (many IP) so nobody
                # already using a key gets locked out by the upgrade.
                if self.database_url:
                    cur = self._run(
                        conn,
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name='api_licenses'")
                    existing = {r[0] for r in cur.fetchall()}
                    cur.close()
                else:
                    cur = self._run(conn, "PRAGMA table_info(api_licenses)")
                    existing = {r[1] for r in cur.fetchall()}
                    cur.close()
                cur = self._run(
                    conn,
                    """CREATE TABLE IF NOT EXISTS api_license_usage_daily (
                        license_id INTEGER NOT NULL,
                        day TEXT NOT NULL,
                        requests INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (license_id, day)
                    )""")
                cur.close()
                for col, ddl in (
                        ("key_type",
                         "TEXT NOT NULL DEFAULT 'public'"),
                        ("bound_ip", "TEXT NOT NULL DEFAULT ''")):
                    if col not in existing:
                        cur = self._run(
                            conn,
                            f"ALTER TABLE api_licenses ADD COLUMN {col} {ddl}")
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
    def create_key(self, buyer, days=30, rate_per_min=60, daily_limit=10000,
                   key_type="public"):
        buyer = str(buyer or "").strip()[:80] or "Buyer"
        days = max(1, min(3650, int(days)))
        rate_per_min = max(1, min(100000, int(rate_per_min)))
        daily_limit = max(1, min(100000000, int(daily_limit)))
        key_type = normalize_key_type(key_type)
        raw = KEY_PREFIX + secrets.token_urlsafe(24)
        now = _now()
        expires = now + timedelta(days=days)
        ph = self._ph
        self._exec(
            f"""INSERT INTO api_licenses
                (buyer, key_hash, key_prefix, plan_days, created_at,
                 expires_at, revoked, rate_per_min, daily_limit, key_type)
                VALUES ({ph},{ph},{ph},{ph},{ph},{ph},0,{ph},{ph},{ph})""",
            (buyer, hash_key(raw), raw[:len(KEY_PREFIX) + 3], days,
             _iso(now), _iso(expires), rate_per_min, daily_limit, key_type))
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

    def set_key_type(self, key_id, key_type):
        """Admin switches a key private<->public. Going public clears
        the bound IP; going private leaves it unbound until first use
        (or keeps an existing binding)."""
        key_type = normalize_key_type(key_type)
        ph = self._ph
        if key_type == "public":
            self._exec(
                f"UPDATE api_licenses SET key_type={ph}, bound_ip='' "
                f"WHERE id={ph}", (key_type, int(key_id)))
        else:
            self._exec(
                f"UPDATE api_licenses SET key_type={ph} WHERE id={ph}",
                (key_type, int(key_id)))
        return self.get(key_id)

    def reset_bound_ip(self, key_id):
        """Unbind a private key so the next IP it is used from binds."""
        self._exec(
            f"UPDATE api_licenses SET bound_ip='' WHERE id={self._ph}",
            (int(key_id),))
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

    def authenticate(self, raw_key, count_request=True, client_ip=None):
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
        # Private key = 1 IP only. First use binds that IP; any other
        # IP is refused until the admin resets the binding. Public
        # keys work from many IPs. No client_ip (internal call) skips
        # the check and never binds.
        if normalize_key_type(row.get("key_type")) == "private":
            client_ip = str(client_ip or "").strip()
            bound_ip = str(row.get("bound_ip") or "").strip()
            if client_ip and not bound_ip:
                # Bind atomically: only the first writer wins, so two
                # IPs racing on a fresh key cannot both get in.
                changed = self._exec(
                    f"UPDATE api_licenses SET bound_ip={self._ph} "
                    f"WHERE id={self._ph} AND (bound_ip='' OR bound_ip IS NULL)",
                    (client_ip, row["id"]))
                if changed:
                    row["bound_ip"] = client_ip
                    bound_ip = client_ip
                else:
                    fresh = self.get(row["id"]) or row
                    bound_ip = str(fresh.get("bound_ip") or "").strip()
                    row["bound_ip"] = bound_ip
            if client_ip and bound_ip and client_ip != bound_ip:
                return row, {
                    "error": "api_key_ip_mismatch",
                    "message": "This is a private API key and it is locked "
                               "to another IP address. Contact "
                               "@LittleMatrix to reset the IP."}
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
        # Daily history for the admin usage graph (Dhaka day).
        with self._lock:
            changed = self._exec(
                f"UPDATE api_license_usage_daily "
                f"SET requests=requests+1 WHERE license_id={ph} AND day={ph}",
                (row["id"], today))
            if not changed:
                self._exec(
                    f"INSERT INTO api_license_usage_daily "
                    f"(license_id, day, requests) VALUES ({ph},{ph},1)",
                    (row["id"], today))
        return row, None

    def usage_series(self, days=14):
        """Requests per Dhaka day for the last `days` days (graph)."""
        days = max(1, min(60, int(days)))
        today = datetime.now(DHAKA).date()
        start = today - timedelta(days=days - 1)
        rows = self._rows(
            f"SELECT day, SUM(requests) AS requests "
            f"FROM api_license_usage_daily WHERE day>={self._ph} "
            f"GROUP BY day", (start.isoformat(),))
        by_day = {r["day"]: int(r["requests"] or 0) for r in rows}
        # Today may predate the history table; fall back to the
        # persisted per-key counter so the graph is never blank today.
        if by_day.get(today.isoformat(), 0) == 0:
            by_day[today.isoformat()] = self.stats()["requests_today"]
        return [{"day": (start + timedelta(days=i)).isoformat(),
                 "label": (start + timedelta(days=i)).strftime("%d %b"),
                 "requests": by_day.get(
                     (start + timedelta(days=i)).isoformat(), 0)}
                for i in range(days)]

    def expiry_alerts(self, within_days=7):
        """Non-revoked keys expired or expiring soon, soonest first."""
        now = _now()
        alerts = []
        for row in self.list_keys():
            if row.get("revoked"):
                continue
            expires = _parse_iso(row.get("expires_at"))
            if not expires or expires - now > timedelta(days=within_days):
                continue
            alerts.append({
                "id": row["id"], "buyer": row["buyer"],
                "key": row["key_prefix"] + "••••",
                "status": self.status_of(row, now),
                "days_left": (expires - now).days,
                "expiry": expires.astimezone(DHAKA).strftime("%d %b %Y"),
            })
        return sorted(alerts, key=lambda a: a["days_left"])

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
        "key": row["key_prefix"] + "••••",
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
        "key_type": normalize_key_type(row.get("key_type")),
        "bound_ip": str(row.get("bound_ip") or ""),
        "days_left": (expires - _now()).days if expires else None,
    }


# -- pages ---------------------------------------------------------------
# Dark glass theme matching the candle viewer (view_candles.CSS):
# deep-black #0a0a0c, emerald #10b981/#34d399, frosted-glass cards and
# buttons (translucent white + backdrop blur + thin light border).
_CSS = """
:root{--bg:#0a0a0c;--panel:#141417;--panel2:#1d1d22;
--border:rgba(255,255,255,.09);--text:#edeef2;--muted:#9a9ca8;
--emerald:#10b981;--cyan:#34d399;--green:#22c55e;--red:#f43f5e;
--amber:#f59e0b}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;color:var(--text);
font-family:system-ui,-apple-system,'Segoe UI',sans-serif;
background:radial-gradient(900px 320px at 50% -80px,
rgba(16,185,129,.16),transparent 70%),var(--bg);
background-attachment:fixed}
a{color:#6ee7b7}
.topbar{height:4px;background:linear-gradient(90deg,transparent,
#10b981,#34d399,transparent)}
.wrap{display:flex;min-height:100vh;align-items:stretch}
.side{width:250px;flex:0 0 250px;padding:28px 20px;display:flex;
flex-direction:column;gap:8px;position:sticky;top:0;height:100vh;
background:rgba(255,255,255,.045);
-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);
border-right:1px solid var(--border);
box-shadow:0 8px 32px rgba(0,0,0,.45)}
.brand{display:flex;gap:12px;align-items:center;margin-bottom:34px}
.logo{width:52px;height:52px;border-radius:12px;display:flex;
align-items:center;justify-content:center;font-weight:800;font-size:17px;
color:#fff;background:linear-gradient(135deg,var(--emerald),var(--cyan))}
.brand b{font-size:19px;letter-spacing:.4px}.brand span{display:block;
color:var(--muted);font-size:13px;font-weight:500;letter-spacing:1px}
.nav{padding:13px 16px;border-radius:10px;color:var(--muted);
text-decoration:none;font-weight:600}
.nav:hover{background:rgba(255,255,255,.07);color:var(--text)}
.nav.on{background:linear-gradient(135deg,var(--emerald),var(--cyan));
color:#fff;font-weight:700}
.side .foot{margin-top:auto;color:var(--muted);font-size:13px}
main{flex:1;padding:34px 38px;max-width:1280px;min-width:0}
h1{margin:0;font-size:36px}.sub{color:var(--muted);margin:8px 0 26px}
.top{display:flex;justify-content:space-between;align-items:start;
gap:16px;flex-wrap:wrap}
.topnav{display:flex;gap:8px;flex-wrap:wrap;align-items:center;
padding:10px 12px;margin-bottom:22px;border-radius:16px;
background:rgba(255,255,255,.045);
-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);
border:1px solid var(--border);box-shadow:0 8px 32px rgba(0,0,0,.45);
position:sticky;top:8px;z-index:50}
.topnav .spacer{flex:1}
.btn{display:inline-block;text-decoration:none;text-align:center;
background:rgba(255,255,255,.07);
-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);
border:1px solid rgba(255,255,255,.14);color:var(--text);
border-radius:10px;padding:11px 22px;font-weight:700;cursor:pointer;
font-size:15px;font-family:inherit;
box-shadow:0 4px 16px rgba(0,0,0,.35),
inset 0 1px 0 rgba(255,255,255,.08),0 0 18px rgba(16,185,129,.10)}
.btn:hover{background:rgba(255,255,255,.12);
border-color:rgba(16,185,129,.55)}
.btn.primary{background:linear-gradient(135deg,var(--emerald),var(--cyan));
border-color:transparent;color:#fff}
.btn.primary:hover{filter:brightness(1.08)}
.btn.small{padding:7px 12px;font-size:13px;border-radius:8px}
.btn.danger{color:#fb7185}
.btn.danger:hover{border-color:rgba(244,63,94,.6);
background:rgba(244,63,94,.12)}
.btn:focus-visible,input:focus-visible{outline:2px solid var(--cyan);
outline-offset:2px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;
margin-bottom:24px}
.card,.panel,.secure{border-radius:16px;
background:rgba(255,255,255,.045);
-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);
border:1px solid var(--border);box-shadow:0 8px 32px rgba(0,0,0,.45)}
.card{padding:20px}
.card .lab{color:var(--muted)}
.card .num{font-size:38px;font-weight:800;margin:6px 0}
.card .hint{color:#4ade80;font-size:13px}
.panel{padding:24px;margin-bottom:22px;scroll-margin-top:84px}
.secure{padding:22px;scroll-margin-top:84px;
border-color:rgba(16,185,129,.35);
background:linear-gradient(rgba(255,255,255,.06),rgba(255,255,255,.02))}
.table-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;min-width:0}
th{color:var(--muted);text-align:left;font-size:12px;letter-spacing:1px;
padding:12px 8px;border-bottom:1px solid var(--border)}
td{padding:15px 8px;border-bottom:1px solid rgba(255,255,255,.06);
vertical-align:middle}
tbody tr:nth-child(even){background:rgba(255,255,255,.02)}
tbody tr:hover{background:rgba(16,185,129,.08)}
.pill{display:inline-block;padding:5px 12px;border-radius:999px;
font-weight:700;font-size:13px;white-space:nowrap}
.Active{background:rgba(34,197,94,.18);color:#4ade80}
.Expiring{background:rgba(245,158,11,.18);color:#fbbf24}
.Revoked,.Expired{background:rgba(244,63,94,.18);color:#fb7185}
input,select{background:#17171b;border:1px solid var(--border);
color:var(--text);border-radius:10px;padding:11px 12px;font-size:14px;
font-family:inherit;outline:none}
input:focus,select:focus{border-color:var(--cyan)}
form.create{display:grid;grid-template-columns:2fr 1fr 1fr 1fr 1.5fr auto;gap:12px}
form.create input,form.create select{width:100%}
label{font-size:12px;color:var(--muted);display:block;margin-bottom:6px;
letter-spacing:.5px}
.actions{display:flex;flex-direction:column;gap:8px;min-width:250px}
.actions form{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.actions input{width:74px;padding:7px 8px;font-size:13px}
.actions select{padding:7px 8px;font-size:13px}
.actions .lab{color:var(--muted);font-size:11px;letter-spacing:.5px}
.warn{background:rgba(245,158,11,.12);border:1px solid rgba(245,158,11,.45);
color:#fcd34d;border-radius:12px;padding:14px 18px;margin-bottom:20px}
.keybox{background:rgba(34,197,94,.10);
border:1px solid rgba(34,197,94,.45);border-radius:12px;
padding:16px 18px;margin-bottom:20px;word-break:break-all}
.keybox code{font-size:15px;color:#a7f3d0}
.center{max-width:430px;margin:7vh auto;padding:0 18px 40px}
.center .panel{padding:30px}.center input{width:100%;margin-bottom:14px}
.center .btn{width:100%}
.admin-box{margin-top:24px;padding-top:22px;
border-top:1px solid var(--border)}
.admin-box h2{margin:0 0 6px;font-size:20px}
.err{color:#fb7185;margin:0 0 14px}
.btn{transition:background .18s,border-color .18s,transform .18s,filter .18s}
.btn:hover{transform:translateY(-1px)}.btn:active{transform:none}
.card{transition:border-color .2s,transform .2s}
.card:hover{border-color:rgba(16,185,129,.4);transform:translateY(-2px)}
::selection{background:rgba(16,185,129,.45)}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:#2e4a3e;border-radius:99px;
border:2px solid #0a0a0c}::-webkit-scrollbar-track{background:#0a0a0c}
.alert-panel{border-color:rgba(245,158,11,.5);
background:linear-gradient(rgba(245,158,11,.10),rgba(255,255,255,.02))}
.alert-row{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
padding:10px 0;border-bottom:1px solid rgba(255,255,255,.07)}
.alert-row:last-child{border-bottom:0}
.graph{display:flex;align-items:flex-end;gap:6px;height:170px;
padding-top:18px}
.bar-col{flex:1;display:flex;flex-direction:column;align-items:center;
justify-content:flex-end;height:100%;min-width:0}
.bar-val{font-size:11px;color:#6ee7b7;font-weight:700;margin-bottom:5px;
font-variant-numeric:tabular-nums}
.bar{width:100%;max-width:42px;border-radius:7px 7px 3px 3px;min-height:3px;
background:linear-gradient(180deg,#34d399,#059669);
box-shadow:0 0 14px rgba(16,185,129,.35);transition:height .5s ease}
.bar.today{background:linear-gradient(180deg,#a7f3d0,#10b981)}
.bar-lab{font-size:10px;color:var(--muted);margin-top:7px;white-space:nowrap;
transform:rotate(-38deg);transform-origin:top left;height:22px}
.key-cell{display:flex;align-items:center;gap:8px;white-space:nowrap}
.key-cell code{color:#a7f3d0}
.copy-btn{padding:5px 10px;font-size:12px}
.used-bar{height:6px;border-radius:99px;background:#26262c;overflow:hidden;
margin-top:6px;min-width:90px}
.used-bar span{display:block;height:100%;
background:linear-gradient(90deg,#10b981,#34d399)}
.used-bar.hot span{background:linear-gradient(90deg,#f59e0b,#f43f5e)}
.expiry-soon{color:#fbbf24;font-weight:700}
.actions{gap:7px;min-width:248px}
.actions form{flex-wrap:nowrap;background:rgba(255,255,255,.035);
border:1px solid rgba(255,255,255,.07);border-radius:11px;padding:7px}
.actions form .btn{white-space:nowrap;flex:0 0 auto}
.actions input{width:66px;flex:0 0 66px}
.actions select{flex:1;min-width:0}
.actions .lab{flex:0 0 auto}
.actions .row-main{display:flex;gap:7px}
.actions .row-main form{flex:1}
.actions .row-main form:last-child{flex:0 0 auto}
.toast{position:fixed;left:50%;bottom:24px;transform:translate(-50%,80px);
background:rgba(16,185,129,.92);color:#fff;font-weight:700;
padding:12px 22px;border-radius:999px;z-index:99;opacity:0;
transition:transform .3s,opacity .3s;box-shadow:0 12px 34px rgba(0,0,0,.5)}
.toast.show{transform:translate(-50%,0);opacity:1}
/* License table fit: stacked Type/Status and Plan/Expiry cells plus
   compact grid action boxes, so the whole table fits the panel width
   instead of the Actions boxes being cut in half at the right edge. */
main{max-width:none;padding:34px 28px}
.panel{padding:20px}
.table-wrap{overflow-x:auto;max-width:100%}
table{min-width:0}
th{padding:12px 6px;white-space:nowrap}
td{padding:14px 5px}
.nowrap{white-space:nowrap}
.stack{display:flex;flex-direction:column;gap:6px;align-items:flex-start}
.pill{padding:5px 9px;font-size:12px}
.key-cell code{font-size:12.5px}
.copy-btn{padding:5px 8px}
.used-bar{min-width:72px}
.actions{min-width:248px;width:248px}
.actions form{padding:6px;gap:5px}
.actions input{width:46px;flex:0 0 46px;padding:7px 6px}
.actions .btn.small{padding:7px 10px}
.actions .lab{font-size:10px}
.actions form.grid2{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.actions form.grid2 label{margin:0}
.actions form.grid2 input{width:100%;flex:none;margin-top:4px}
.actions form.grid2 .btn{grid-column:1/-1}
.actions form.type-form{display:grid;grid-template-columns:1fr auto;
align-items:end;gap:6px}
.actions form.type-form label{margin:0}
.actions form.type-form select{width:100%;margin-top:4px;padding:7px 6px}
@media(prefers-reduced-motion:reduce){*{transition:none!important;
animation:none!important;scroll-behavior:auto!important}}
@media(max-width:1250px){.side{display:none}}
@media(max-width:900px){.side{display:none}
.cards{grid-template-columns:1fr 1fr}form.create{grid-template-columns:1fr}
main{padding:22px 16px}h1{font-size:28px}table{font-size:13px}}
"""


def _page(title, body):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>{FAVICON_LINK}<style>{_CSS}</style></head>
<body><div class="topbar"></div>{body}</body></html>"""


def login_html(error="", is_admin=False):
    """API-key + admin login. The admin option is ALWAYS on this page:
    a password form when logged out, Open Admin Panel + Logout when the
    admin cookie is already valid (so it never 'disappears')."""
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    if is_admin:
        admin_box = """<div class="admin-box"><h2>Admin</h2>
<p class="sub" style="margin:0 0 14px">You are already logged in as admin.</p>
<a class="btn primary" href="/admin">Open Admin Panel</a>
<p style="margin:12px 0 0"><a class="btn" href="/admin/logout">Admin Logout</a></p>
</div>"""
    else:
        admin_box = """<div class="admin-box"><h2>Admin</h2>
<p class="sub" style="margin:0 0 14px">Owner only — manage buyer API keys.</p>
<form method="post" action="/admin/login">
<label for="adminPassword">ADMIN PASSWORD</label>
<input id="adminPassword" name="password" type="password"
autocomplete="current-password" required>
<button class="btn primary" type="submit">Admin Login</button></form>
</div>"""
    body = f"""<div class="center"><div class="brand"><div class="logo">BF</div>
<div><b>BLUE FISH</b><span>PRIME API</span></div></div>
<div class="panel"><h1 style="font-size:26px">API Access</h1>
<p class="sub">Enter your API key to open the candle viewer.</p>{err}
<form method="post" action="/login">
<label for="apiKey">API KEY</label>
<input id="apiKey" name="api_key" placeholder="bfp_live_..." required>
<button class="btn" type="submit">Open Viewer</button></form>
{admin_box}
</div><p class="sub">No key = no data &nbsp;•&nbsp; Contact: @LittleMatrix
&nbsp;•&nbsp; Admin panel: <a href="/admin">/admin</a></p>
</div>"""
    return _page("BLUE FISH PRIME API", body)


def admin_html(store, csrf, new_key=None):
    stats = store.stats()
    rows_html = []
    for row in store.list_keys():
        p = public_row(row)
        if p["status"] == "Revoked":
            toggle = (
                f'<form method="post" action="/admin/keys/{p["id"]}/reactivate">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<button class="btn small" type="submit">Reactivate</button>'
                f'</form>')
        else:
            toggle = (
                f'<form method="post" action="/admin/keys/{p["id"]}/revoke" '
                f'onsubmit="return confirm(\'Revoke this key now?\')">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<button class="btn small danger" type="submit">Revoke</button>'
                f'</form>')
        is_private = p["key_type"] == "private"
        type_cell = (
            f'<span class="pill {"Expiring" if is_private else "Active"}">'
            f'{"Private · 1 IP" if is_private else "Public · Many IP"}</span>'
            + (f'<span style="color:var(--muted);font-size:12px">'
               f'{html.escape(p["bound_ip"]) if p["bound_ip"] else "IP not bound yet"}'
               f'</span>' if is_private else ""))
        actions = (
            f'<div class="actions"><div class="row-main">'
            f'<form method="post" action="/admin/keys/{p["id"]}/renew">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<span class="lab">DAYS</span>'
            f'<input name="days" type="number" value="30" min="1" '
            f'aria-label="Renew days">'
            f'<button class="btn small primary" type="submit">Renew</button>'
            f'</form>{toggle}</div>'
            f'<form class="grid2" method="post" '
            f'action="/admin/keys/{p["id"]}/limits">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<label><span class="lab">REQ/MIN</span>'
            f'<input name="rate_per_min" type="number" min="1" '
            f'value="{p["rate_per_min"]}" aria-label="Requests per minute">'
            f'</label>'
            f'<label><span class="lab">REQ/DAY</span>'
            f'<input name="daily_limit" type="number" min="1" '
            f'value="{p["daily_limit"]}" aria-label="Requests per day">'
            f'</label>'
            f'<button class="btn small" type="submit">Save Limits</button>'
            f'</form>'
            f'<form class="type-form" method="post" '
            f'action="/admin/keys/{p["id"]}/type">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<label><span class="lab">TYPE</span>'
            f'<select name="key_type" aria-label="Key type">'
            f'<option value="private"{" selected" if is_private else ""}>'
            f'Private (1 IP only)</option>'
            f'<option value="public"{" selected" if not is_private else ""}>'
            f'Public (many IP)</option></select></label>'
            f'<button class="btn small" type="submit">Save Type</button>'
            f'</form>'
            + (f'<form method="post" action="/admin/keys/{p["id"]}/reset_ip" '
               f'onsubmit="return confirm(\'Reset bound IP? The next IP '
               f'that uses this key will bind.\')">'
               f'<input type="hidden" name="csrf" value="{csrf}">'
               f'<button class="btn small danger" type="submit">'
               f'Reset IP</button></form>' if is_private else "")
            + f'</div>')
        used_pct = min(100, round(
            100 * p["requests_today"] / max(1, p["daily_limit"])))
        days_left = p.get("days_left")
        plan_sub = f'{p["plan_days"]} Days'
        if p["status"] == "Expired":
            expiry_cell = (f'<span class="nowrap">{p["expiry"]}</span><br>'
                           f'<span class="expiry-soon">{plan_sub} · expired</span>')
        elif days_left is not None and days_left <= 7:
            expiry_cell = (f'<span class="nowrap">{p["expiry"]}</span><br>'
                           f'<span class="expiry-soon">'
                           f'{plan_sub} · {max(0, days_left)}d left</span>')
        elif days_left is not None:
            expiry_cell = (f'<span class="nowrap">{p["expiry"]}</span><br>'
                           f'<span style="color:var(--muted);font-size:12px">'
                           f'{plan_sub} · {days_left}d left</span>')
        else:
            expiry_cell = (f'<span class="nowrap">{p["expiry"]}</span><br>'
                           f'<span style="color:var(--muted);font-size:12px">'
                           f'{plan_sub}</span>')
        rows_html.append(
            f'<tr><td><b>{html.escape(str(p["buyer"]))}</b></td>'
            f'<td><span class="key-cell"><code>{html.escape(p["key"])}</code>'
            f'<button class="btn small copy-btn" type="button" '
            f'data-copy="{html.escape(p["key"], quote=True)}" '
            f'title="Copy key ID (full key is shown only once at creation)">'
            f'Copy</button></span></td>'
            f'<td><span class="stack">{type_cell}'
            f'<span class="pill {p["status"]}">● {p["status"]}</span>'
            f'</span></td>'
            f'<td>{expiry_cell}</td>'
            f'<td class="nowrap">{p["requests_today"]:,}/{p["daily_limit"]:,}'
            f'<div class="used-bar{" hot" if used_pct >= 80 else ""}">'
            f'<span style="width:{used_pct}%"></span></div></td>'
            f'<td>{actions}</td></tr>')
    warn = "" if storage_is_persistent() else (
        '<div class="warn">Warning: license storage is not persistent yet. '
        'Set LICENSE_DATABASE_URL (writable Postgres) or mount a volume and '
        'set LICENSE_DB_PATH=/data/licenses.db in Coolify, or keys can be '
        'lost on redeploy.</div>')
    keybox = ""
    if new_key:
        keybox = (
            f'<div class="keybox"><b>New API key — copy it now, '
            f'it will not be shown again:</b><br><br>'
            f'<code id="newKey">{html.escape(new_key)}</code><br><br>'
            f'<button class="btn small primary" type="button" id="copyKey" '
            f'data-copy="{html.escape(new_key, quote=True)}">Copy Key</button>'
            f'</div>')
    series = store.usage_series(14)
    peak = max([d["requests"] for d in series] + [1])
    graph = "".join(
        f'<div class="bar-col" title="{d["day"]}: {d["requests"]:,} requests">'
        f'<div class="bar-val">{d["requests"]:,}</div>'
        f'<div class="bar{" today" if i == len(series) - 1 else ""}" '
        f'style="height:{max(2, round(118 * d["requests"] / peak))}px"></div>'
        f'<div class="bar-lab">{d["label"]}</div></div>'
        for i, d in enumerate(series))
    alerts = store.expiry_alerts(7)
    alert_panel = ""
    if alerts:
        alert_rows = "".join(
            f'<div class="alert-row"><span><b>{html.escape(str(a["buyer"]))}</b>'
            f' &nbsp;<code>{html.escape(a["key"])}</code></span>'
            f'<span class="pill {a["status"]}">● {a["status"]}</span>'
            f'<span>{"expired " + a["expiry"] if a["status"] == "Expired" else a["expiry"] + " · " + str(max(0, a["days_left"])) + "d left"}'
            f'</span><a class="btn small primary" href="#keys">Renew</a></div>'
            for a in alerts)
        alert_panel = (
            f'<div class="panel alert-panel" id="alerts">'
            f'<h2 style="margin-top:0">Expiry Alert '
            f'<span class="pill Expiring">{len(alerts)}</span></h2>'
            f'<p class="sub" style="margin-top:0">These keys expire within '
            f'7 days or already expired — renew before buyers lose access.</p>'
            f'{alert_rows}</div>')
    body_rows = "".join(rows_html) or (
        '<tr><td colspan="6" style="color:var(--muted)">No keys yet. '
        'Create the first buyer key above.</td></tr>')
    body = f"""<div class="wrap">
<aside class="side"><div class="brand"><div class="logo">BF</div>
<div><b>BLUE FISH</b><span>PRIME API</span></div></div>
<a class="nav" href="/">Candle Viewer</a>
<a class="nav on" href="#keys">API Keys</a>
<a class="nav" href="#create">Create Key</a>
<a class="nav" href="#usage">Usage</a>
<a class="nav" href="#graph">Usage Graph</a>
<a class="nav" href="#alerts">Expiry Alert</a>
<a class="nav" href="#secure">Secure Access</a>
<a class="nav" href="/login">Login Page</a>
<a class="nav" href="/admin/logout">Logout</a>
<div class="foot">bluefishprime.my</div></aside>
<main>
<nav class="topnav" aria-label="Admin">
<a class="btn small" href="/">Candle Viewer</a>
<a class="btn small" href="#keys">API Keys</a>
<a class="btn small primary" href="#create">+ Create Key</a>
<a class="btn small" href="#usage">Usage</a>
<span class="spacer"></span>
<a class="btn small danger" href="/admin/logout">Logout</a></nav>
<div class="top"><div><h1>API License System</h1>
<p class="sub">Manage buyer access, expiry and request limits</p></div>
<a class="btn primary" href="#create">+&nbsp; Create Key</a></div>
{warn}{keybox}
<div class="cards" id="usage">
<div class="card"><div class="lab">Active Keys</div>
<div class="num">{stats['active']}</div><div class="hint">of {stats['total']} total</div></div>
<div class="card"><div class="lab">Requests Today</div>
<div class="num">{stats['requests_today']:,}</div><div class="hint">Dhaka day</div></div>
<div class="card"><div class="lab">Expiring Soon</div>
<div class="num">{stats['expiring']}</div><div class="hint">within 7 days</div></div>
<div class="card"><div class="lab">Blocked Keys</div>
<div class="num">{stats['revoked']}</div><div class="hint">revoked</div></div>
</div>
{alert_panel}
<div class="panel" id="graph"><div class="top">
<h2 style="margin:0">Usage Graph</h2>
<span style="color:var(--muted)">Last 14 days · requests per day (Dhaka)</span></div>
<div class="graph">{graph}</div></div>
<div class="panel" id="create"><h2 style="margin-top:0">Create Key</h2>
<form class="create" method="post" action="/admin/keys">
<input type="hidden" name="csrf" value="{csrf}">
<div><label for="buyer">BUYER NAME</label>
<input id="buyer" name="buyer" required placeholder="Trader Rahim"></div>
<div><label for="days">DAYS</label>
<input id="days" name="days" type="number" value="30" min="1"></div>
<div><label for="rate">REQ / MIN</label>
<input id="rate" name="rate_per_min" type="number" value="60" min="1"></div>
<div><label for="daily">REQ / DAY</label>
<input id="daily" name="daily_limit" type="number" value="10000" min="1"></div>
<div><label for="keyType">KEY TYPE</label>
<select id="keyType" name="key_type">
<option value="private" selected>Private (1 IP only)</option>
<option value="public">Public (many IP)</option>
</select></div>
<div><label>&nbsp;</label>
<button class="btn primary" type="submit">Create</button></div>
</form></div>
<div class="panel" id="keys"><div class="top">
<h2 style="margin:0">License Keys</h2>
<span><input id="search" type="search" placeholder="Search key..."
aria-label="Search keys">
<button class="btn small" type="button" id="clearSearch">Clear</button></span></div>
<div class="table-wrap"><table><thead><tr><th>BUYER</th><th>API KEY</th>
<th>TYPE / STATUS</th><th>PLAN / EXPIRY</th><th>USED TODAY</th><th>ACTIONS</th>
</tr></thead><tbody id="rows">{body_rows}</tbody></table></div></div>
<div class="secure" id="secure"><h2 style="margin-top:0">Secure Access</h2>
<p>No key = no data &nbsp;•&nbsp; Expiry auto-off &nbsp;•&nbsp;
Rate limit &nbsp;•&nbsp; Revoke anytime</p>
<p style="color:var(--muted)"><b>Private key</b> works from 1 IP only —
the first IP that uses it locks to the key, every other IP is refused
(use Reset IP when the buyer changes IP). <b>Public key</b> works from
many IPs.</p>
<p style="color:var(--muted)">Buyers send the key as header
<code>X-API-Key: bfp_live_...</code> (or Authorization: Bearer).
Check a key: <code>GET /api/license/me</code></p></div>
</main></div><script>
(function () {{
  var search = document.getElementById('search');
  function filterRows() {{
    var q = search.value.toLowerCase();
    document.querySelectorAll('#rows tr').forEach(function (tr) {{
      tr.style.display =
        tr.textContent.toLowerCase().includes(q) ? '' : 'none';
    }});
  }}
  if (search) search.addEventListener('input', filterRows);
  var clear = document.getElementById('clearSearch');
  if (clear) clear.addEventListener('click', function () {{
    search.value = ''; filterRows(); search.focus();
  }});
  document.querySelectorAll('a[href="#create"]').forEach(function (a) {{
    a.addEventListener('click', function () {{
      setTimeout(function () {{
        var b = document.getElementById('buyer');
        if (b) b.focus({{preventScroll: true}});
      }}, 350);
    }});
  }});
  var toast = document.createElement('div');
  toast.className = 'toast'; toast.textContent = 'Copied';
  document.body.appendChild(toast);
  var toastTimer = null;
  function showToast(msg) {{
    toast.textContent = msg; toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {{
      toast.classList.remove('show');
    }}, 1800);
  }}
  document.querySelectorAll('[data-copy]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      var text = btn.getAttribute('data-copy') || '';
      var old = btn.textContent;
      function done() {{
        btn.textContent = 'Copied'; showToast('Copied to clipboard');
        setTimeout(function () {{ btn.textContent = old; }}, 1800);
      }}
      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(text).then(done, function () {{
          window.prompt('Copy:', text);
        }});
      }} else {{
        var ta = document.createElement('textarea');
        ta.value = text; document.body.appendChild(ta);
        ta.select();
        try {{ document.execCommand('copy'); done(); }}
        catch (e) {{ window.prompt('Copy:', text); }}
        ta.remove();
      }}
    }});
  }});
}})();
</script>"""
    return _page("API License System — BLUE FISH PRIME", body)
