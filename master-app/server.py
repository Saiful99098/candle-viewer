"""BLUE FISH PRIME master app server. Stdlib only, runs 24/7 on Coolify.
Env: PORT, APP_DB_PATH, APP_SECRET, ADMIN_PASSWORD,
     DATA_API_BASE (default https://bluefishprime.my), DATA_API_KEY (license key, server-side only)
Free: cataloger/checker 7/day, max 5 assets. Premium: unlimited, 40 assets.
"""
import os, json, time, hmac, hashlib, secrets, sqlite3, urllib.request, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from pathlib import Path
import engine

ROOT=Path(__file__).parent
DB=os.environ.get("APP_DB_PATH", str(ROOT/"app.db"))
SECRET=os.environ.get("APP_SECRET","dev-only-change-me").encode()
ADMIN=os.environ.get("ADMIN_PASSWORD","")
DATA_BASE=os.environ.get("DATA_API_BASE","https://bluefishprime.my").rstrip("/")
DATA_KEY=os.environ.get("DATA_API_KEY","")
DHAKA=timezone(timedelta(hours=6))
FREE_DAILY=7; FREE_ASSETS=5; PREMIUM_ASSETS=40

def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    c.executescript("""CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY, username TEXT UNIQUE, pw TEXT, premium_until TEXT, created TEXT);
      CREATE TABLE IF NOT EXISTS usage(username TEXT, day TEXT, feature TEXT, n INTEGER,
      PRIMARY KEY(username,day,feature));""")
    return c

def hash_pw(pw,salt=None):
    salt=salt or secrets.token_hex(16)
    h=hashlib.pbkdf2_hmac("sha256",pw.encode(),bytes.fromhex(salt),120_000).hex()
    return f"{salt}${h}"
def verify_pw(pw,stored):
    try: return hmac.compare_digest(hash_pw(pw,stored.split("$")[0]),stored)
    except Exception: return False
def make_token(username):
    exp=int(time.time())+7*86400
    body=f"{username}.{exp}"
    sig=hmac.new(SECRET,body.encode(),hashlib.sha256).hexdigest()
    return f"{body}.{sig}"
def parse_token(tok):
    try:
        user,exp,sig=tok.rsplit(".",2)
        if int(exp)<time.time(): return None
        good=hmac.new(SECRET,f"{user}.{exp}".encode(),hashlib.sha256).hexdigest()
        return user if hmac.compare_digest(sig,good) else None
    except Exception: return None

def today(): return datetime.now(DHAKA).strftime("%Y-%m-%d")
def user_row(username):
    with db() as c: return c.execute("SELECT * FROM users WHERE username=?",(username,)).fetchone()
def is_premium(row):
    return bool(row and row["premium_until"] and row["premium_until"]>datetime.now(DHAKA).isoformat())
def use_quota(username,feature,premium):
    if premium: return True
    with db() as c:
        r=c.execute("SELECT n FROM usage WHERE username=? AND day=? AND feature=?",
                    (username,today(),feature)).fetchone()
        n=r["n"] if r else 0
        if n>=FREE_DAILY: return False
        c.execute("INSERT INTO usage VALUES(?,?,?,1) ON CONFLICT(username,day,feature) DO UPDATE SET n=n+1",
                  (username,today(),feature)); c.commit()
    return True

def fetch_json(path):
    req=urllib.request.Request(DATA_BASE+path,headers={"X-API-Key":DATA_KEY,"User-Agent":"BlueFishApp/1.0"})
    with urllib.request.urlopen(req,timeout=20) as r: return json.loads(r.read())

class LiveDataError(Exception): pass

def get_candles(asset,date=None):
    """LIVE data only — no demo fallback. Raises if key missing/upstream fails."""
    if not DATA_KEY:
        raise LiveDataError("live_data_not_configured: set DATA_API_KEY (private license key) in Coolify env")
    q="/api/candles?asset="+urllib.parse.quote(asset)
    if date: q+="&date="+date
    try: d=fetch_json(q)
    except Exception as e: raise LiveDataError(f"live_data_unavailable: {e}")
    candles=d.get("candles",[])
    if not candles: raise LiveDataError("live_data_empty: no candles for "+asset)
    return candles,False

def get_payouts():
    if not DATA_KEY: return {}
    try:
        d=fetch_json("/api/payouts")
        return {r["asset"]:r for r in d.get("payouts",[]) if r.get("asset")}
    except Exception: return {}

class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send_json(self,obj,code=200):
        b=json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get("Content-Length",0))
        try: return json.loads(self.rfile.read(n) or b"{}")
        except Exception: return {}
    def auth_user(self):
        tok=self.headers.get("Authorization","").removeprefix("Bearer ").strip()
        u=parse_token(tok); return user_row(u) if u else None
    def require(self):
        row=self.auth_user()
        if not row: self.send_json({"error":"login_required"},401)
        return row

    def do_GET(self):
        p=urllib.parse.urlparse(self.path); q=urllib.parse.parse_qs(p.query)
        if p.path=="/health": return self.send_json({"ok":True,"live":bool(DATA_KEY)})
        if p.path=="/api/me":
            row=self.require()
            if row: return self.send_json({"username":row["username"],"premium":is_premium(row),
                                           "premium_until":row["premium_until"]})
            return
        if p.path=="/api/assets":
            if not self.require(): return
            if DATA_KEY:
                try: return self.send_json(fetch_json("/api/assets"))
                except Exception as e: return self.send_json({"error":str(e)},502)
            return self.send_json({"error":"live_data_not_configured",
                "message":"Live data key not set on server (DATA_API_KEY)."},503)
        if p.path=="/api/candles":
            if not self.require(): return
            asset=q.get("asset",["USDMXN_otc"])[0]
            try:
                candles,_=get_candles(asset,q.get("date",[None])[0])
                return self.send_json({"asset":asset,"candles":candles,"live":True})
            except LiveDataError as e: return self.send_json({"error":str(e)},503)
        if p.path=="/api/live-signal":
            if not self.require(): return
            asset=q.get("asset",["USDMXN_otc"])[0]
            try: candles,_=get_candles(asset)
            except LiveDataError as e: return self.send_json({"error":str(e)},503)
            pay=get_payouts().get(asset,{})
            return self.send_json({"asset":asset,"live":True,"payout":pay.get("payout"),
                                   "price":candles[-1]["close"] if candles else None,
                                   **engine.live_signal(candles)})
        # static / PWA
        name="index.html" if p.path in ("/","/app") else p.path.lstrip("/")
        f=(ROOT/"static"/name).resolve()
        if ROOT.joinpath("static").resolve() in f.parents and f.is_file():
            data=f.read_bytes(); ct={".html":"text/html",".js":"text/javascript",
                ".css":"text/css",".json":"application/json",".svg":"image/svg+xml"}.get(f.suffix,"text/plain")
            self.send_response(200); self.send_header("Content-Type",ct)
            self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data); return
        self.send_json({"error":"not_found"},404)

    def do_POST(self):
        p=urllib.parse.urlparse(self.path); b=self.body()
        if p.path=="/api/auth/register":
            u=str(b.get("username","")).strip().lower(); pw=str(b.get("password",""))
            if len(u)<3 or len(pw)<6: return self.send_json({"error":"username 3+, password 6+"},400)
            try:
                with db() as c:
                    c.execute("INSERT INTO users(username,pw,premium_until,created) VALUES(?,?,NULL,?)",
                              (u,hash_pw(pw),datetime.now(DHAKA).isoformat())); c.commit()
            except sqlite3.IntegrityError: return self.send_json({"error":"username_taken"},409)
            return self.send_json({"token":make_token(u),"username":u,"premium":False,"message":"account_created"},201)
        if p.path=="/api/auth/login":
            u=str(b.get("username","")).strip().lower(); row=user_row(u)
            if not row or not verify_pw(str(b.get("password","")),row["pw"]):
                return self.send_json({"error":"wrong_login","message":"Wrong username or password"},401)
            return self.send_json({"token":make_token(u),"username":u,"premium":is_premium(row)})
        if p.path=="/api/admin/grant":
            if not ADMIN or self.headers.get("X-Admin-Password")!=ADMIN:
                return self.send_json({"error":"admin_only"},403)
            u=str(b.get("username","")).lower(); days=int(b.get("days",30))
            row=user_row(u)
            if not row: return self.send_json({"error":"no_user"},404)
            base=datetime.now(DHAKA)
            if is_premium(row): base=datetime.fromisoformat(row["premium_until"])
            until=(base+timedelta(days=days)).isoformat()
            with db() as c:
                c.execute("UPDATE users SET premium_until=? WHERE username=?",(until,u)); c.commit()
            return self.send_json({"username":u,"premium_until":until})
        row=self.require()
        if not row: return
        premium=is_premium(row)
        if p.path=="/api/cataloger":
            assets=list(b.get("assets",[]))[:PREMIUM_ASSETS if premium else FREE_ASSETS]
            if not assets: return self.send_json({"error":"no_assets"},400)
            if not use_quota(row["username"],"cataloger",premium):
                return self.send_json({"error":"free_limit","message":"Free 7/day done. Premium = unlimited."},403)
            days=min(int(b.get("days",7)),30 if premium else 7)
            hist={}
            try:
                for a in assets:
                    hist[a]=[]
                    for off in range(days,0,-1):
                        d=(datetime.now(DHAKA).date()-timedelta(days=off)).isoformat()
                        candles,dm=get_candles(a,d); hist[a].append(candles)
            except LiveDataError as e: return self.send_json({"error":str(e)},503)
            r=engine.cataloger(hist,assets,winrate=float(b.get("winrate",80)),
                               gale=int(b.get("gale",1)))
            return self.send_json({**r,"live":True,"premium":premium})
        if p.path in ("/api/checker","/api/backtest"):
            if not use_quota(row["username"],"checker",premium):
                return self.send_json({"error":"free_limit"},403)
            signals=b.get("signals",[])[:400 if premium else 50]
            date=b.get("date") or today()
            by={}
            try:
                for a in {s["asset"] for s in signals}: by[a],_=get_candles(a,date)
            except LiveDataError as e: return self.send_json({"error":str(e)},503)
            return self.send_json(engine.check_list(signals,by))
        self.send_json({"error":"not_found"},404)

if __name__=="__main__":
    port=int(os.environ.get("PORT","8002"))
    print(f"BLUE FISH master app on :{port} live={bool(DATA_KEY)}",flush=True)
    ThreadingHTTPServer(("0.0.0.0",port),H).serve_forever()
