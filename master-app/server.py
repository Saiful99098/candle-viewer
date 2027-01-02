"""BLUE FISH PRIME master app server. Stdlib only, runs 24/7 on Coolify.
Env: PORT, APP_DB_PATH, APP_SECRET, ADMIN_PASSWORD,
     DATA_API_BASE (default https://bluefishprime.my), DATA_API_KEY (license key, server-side only)
Free: cataloger/checker 7/day, max 5 assets. Premium: unlimited, 40 assets.
"""
import os, json, time, hmac, hashlib, secrets, sqlite3, threading, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from pathlib import Path
import engine, checker as checker_mod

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

_CACHE={}
def get_candles(asset,date=None):
    key=(asset,date)
    if date and date<today() and key in _CACHE and time.time()-_CACHE[key][0]<1800:
        return _CACHE[key][1],False
    candles,_=_get_candles_live(asset,date)
    if date and date<today(): _CACHE[key]=(time.time(),candles)
    return candles,False
def _get_candles_live(asset,date=None):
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

def _weights(q):
    """Per-engine weights from client history stats, bounded in engine."""
    out={}
    for k in ("msc","smc","mom","lvl"):
        v=q.get("w_"+k,[None])[0]
        if v is not None:
            try: out[k]=float(v)
            except ValueError: pass
    return out

_BEST_CACHE={}
def get_payouts():
    if not DATA_KEY: return {}
    try:
        d=fetch_json("/api/payouts")
        return {r["asset"]:r for r in d.get("payouts",[]) if r.get("asset")}
    except Exception: return {}

def judge_terminal(candles,entry_hhmm,tf,signal,now=None):
    """WIN/LOSS/DOJI/PENDING/NO DATA for a terminal signal after expiry.
    MTG1-aware like the checker: entry tf-block decides, a loss may still
    win on the next tf-block. DOJI verbatim (close==open). Never guesses:
    missing deciding candle = PENDING inside grace, then NO DATA."""
    now=now or datetime.now(DHAKA)
    try:
        eh,em=(int(x) for x in str(entry_hhmm).split(":"))
        tf=int(tf)
    except Exception:
        return {"result":"NO DATA","stage":None}
    if tf not in (1,2,3,5) or signal not in ("CALL","PUT"):
        return {"result":"NO DATA","stage":None}
    entry_min=eh*60+em
    now_min=now.hour*60+now.minute+now.second/60
    book={c.get("time"):c for c in candles or []}
    want=1 if signal=="CALL" else -1
    for step in range(2):
        start=entry_min+step*tf
        stage="M1" if step==0 else "MTG1"
        if now_min<start+tf:
            return {"result":"PENDING","stage":stage}
        first=book.get(f"{start//60:02d}:{start%60:02d}")
        last_min=start+tf-1
        last=book.get(f"{last_min//60:02d}:{last_min%60:02d}")
        if not first or not last:
            if now_min<start+tf+2:  # grace for the official candle to land
                return {"result":"PENDING","stage":stage}
            return {"result":"NO DATA","stage":stage}
        colour=(last["close"]>first["open"])-(last["close"]<first["open"])
        if colour==0:
            return {"result":"DOJI","stage":stage}
        if colour==want:
            return {"result":"WIN","stage":stage}
        if step==1:
            return {"result":"LOSS","stage":stage}
    return {"result":"PENDING","stage":None}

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
        if p.path=="/api/terminal":
            if not self.require(): return
            asset=q.get("asset",["USDMXN_otc"])[0]
            try: tf=max(1,min(5,int(q.get("tf",["1"])[0])))
            except ValueError: tf=1
            if tf not in (1,2,3,5): tf=1
            try: candles,_=get_candles(asset)
            except LiveDataError as e: return self.send_json({"error":str(e)},503)
            pay=get_payouts().get(asset,{})
            now=datetime.now(DHAKA)
            # next tf-aligned candle boundary = entry, expiry = entry+tf
            slot=(now.hour*60+now.minute)//tf
            entry_min=(slot+1)*tf
            entry=now.replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(minutes=entry_min)
            change=None
            if len(candles)>60 and candles[-61]["close"]:
                change=round((candles[-1]["close"]-candles[-61]["close"])
                             /candles[-61]["close"]*100,2)
            return self.send_json({"asset":asset,"live":True,"tf":tf,
                "payout":pay.get("payout"),"change":change,
                "server_time":now.strftime("%H:%M:%S"),
                "entry_time":entry.strftime("%H:%M"),
                "expiry_time":(entry+timedelta(minutes=tf)).strftime("%H:%M"),
                "seconds_to_entry":max(0,int((entry-now).total_seconds())),
                "entry_date":entry.strftime("%Y-%m-%d"),
                "entry_ts":int(entry.timestamp()),
                "expiry_ts":int((entry+timedelta(minutes=tf)).timestamp()),
                **engine.terminal(candles,tf,_weights(q))})
        if p.path=="/api/terminal-best":
            if not self.require(): return
            try: tf=max(1,min(5,int(q.get("tf",["1"])[0])))
            except ValueError: tf=1
            if tf not in (1,2,3,5): tf=1
            assets=[a for a in q.get("assets",[""])[0].split(",") if a][:12]
            if not assets: return self.send_json({"error":"no_assets"},400)
            ck=(tuple(assets),tf)
            if ck in _BEST_CACHE and time.time()-_BEST_CACHE[ck][0]<60:
                return self.send_json(_BEST_CACHE[ck][1])
            results=[]
            for a in assets:
                try: candles,_=get_candles(a)
                except LiveDataError: continue
                t=engine.terminal(candles,tf,_weights(q))
                results.append({"asset":a,"signal":t["signal"],"agree":t["agree"],
                                "agreement":t["agreement"],"confidence":t["confidence"]})
            results.sort(key=lambda r:(r["signal"]=="WAIT",-r["agree"],-r["agreement"]))
            out={"tf":tf,"results":results,"best":results[0] if results else None}
            _BEST_CACHE[ck]=(time.time(),out)
            return self.send_json(out)
        if p.path=="/api/terminal-result":
            if not self.require(): return
            asset=q.get("asset",["USDMXN_otc"])[0]
            date=q.get("date",[today()])[0]
            try: tf=max(1,min(5,int(q.get("tf",["1"])[0])))
            except ValueError: tf=1
            if tf not in (1,2,3,5): tf=1
            signal=q.get("signal",[""])[0].upper()
            entry=q.get("entry",[""])[0]
            try: candles,_=get_candles(asset,date)
            except LiveDataError as e: return self.send_json({"error":str(e)},503)
            now=datetime.now(DHAKA)
            # signals from a past date are fully decided: judge with end-of-day clock
            judge_now=now if date>=today() else now.replace(hour=23,minute=59,second=59)
            return self.send_json({"asset":asset,"date":date,"entry_time":entry,
                "tf":tf,"signal":signal,**judge_terminal(candles,entry,tf,signal,judge_now)})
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
            raw=b.get("assets",[])
            assets=list(dict.fromkeys(str(a).strip() for a in raw if str(a).strip())) \
                if isinstance(raw,list) else []
            assets=assets or ["BRLUSD_otc","USDBDT_otc","XRPUSD_otc","USDINR_otc","USDDZD_otc","USDCOP_otc","USDPHP_otc","USDEGP_otc","NZDJPY_otc","ETHUSD_otc"]
            assets=assets[:PREMIUM_ASSETS if premium else FREE_ASSETS]
            days=max(1,min(int(b.get("days",7)),30 if premium else 7))
            winrate=max(50,min(99,float(b.get("winrate",80))))
            gale=max(0,min(3,int(b.get("gale",1))))
            jobs=[(a,(datetime.now(DHAKA).date()-timedelta(days=off)).isoformat())
                  for a in assets for off in range(days,0,-1)]
            hist={a:[] for a in assets}; skipped_days=0
            def fetch(job):
                # One empty/closed asset (e.g. AUDCAD on a weekend) must
                # never kill the whole list — skip that asset/day only.
                try: return job,get_candles(job[0],job[1])[0],None
                except LiveDataError as e: return job,None,str(e)
            with ThreadPoolExecutor(max_workers=8) as ex:
                results=list(ex.map(fetch,jobs))
            errors=[e for _,c,e in results if e]
            if errors and all("live_data_not_configured" in e for e in errors):
                return self.send_json({"error":errors[0],
                    "message":"Live data key not set on server (DATA_API_KEY)."},503)
            for (a,d),candles,err in results:
                if candles: hist[a].append(candles)
                else: skipped_days+=1
            # need at least 2 prior days for a meaningful cataloger read
            used=[a for a in assets if len(hist[a])>=2]
            skipped=[a for a in assets if a not in used]
            if not used:
                return self.send_json({"error":"live_data_empty",
                    "message":"No live candle data for the selected assets. "
                              "Try OTC assets or another market.",
                    "skipped_assets":skipped},503)
            if not use_quota(row["username"],"cataloger",premium):
                return self.send_json({"error":"free_limit","message":"Free 7/day done. Premium = unlimited."},403)
            r=engine.cataloger(hist,used,winrate=winrate,gale=gale)
            return self.send_json({**r,"live":True,"premium":premium,
                                   "assets_used":used,"skipped_assets":skipped,
                                   "skipped_days":skipped_days})
        if p.path in ("/api/checker","/api/backtest"):
            # Accept pasted text (preferred) or a signals array. Validate
            # everything before quota, so a bad/empty list never burns a use.
            if isinstance(b.get("text"),str):
                parsed=checker_mod.parse_signal_lines(b["text"])
                signals,invalid=parsed["signals"],parsed["invalid"]
                duplicates=parsed["duplicates"]
            else:
                signals=b.get("signals") or []
                invalid=[]; duplicates=0
                if not isinstance(signals,list):
                    return self.send_json({"error":"bad_signals"},400)
            if not signals:
                return self.send_json({"error":"no_signals",
                    "message":"No valid signal lines found. Example: USDMXN-OTC,10:15 M1 CALL",
                    "invalid":invalid},400)
            limit=400 if premium else 50
            if len(signals)>limit:
                return self.send_json({"error":"too_many_signals",
                    "message":f"Max {limit} signals per check."},400)
            date=str(b.get("date") or today())
            try: checked=datetime.strptime(date,"%Y-%m-%d").date()
            except ValueError:
                return self.send_json({"error":"bad_date",
                    "message":"Date must be YYYY-MM-DD."},400)
            if checked>datetime.now(DHAKA).date():
                return self.send_json({"error":"future_date",
                    "message":"Future date cannot be checked yet."},400)
            by={}
            try:
                wanted={checker_mod.normalize_asset(s["asset"]) for s in signals
                        if isinstance(s,dict) and s.get("asset")}
            except Exception:
                return self.send_json({"error":"bad_signals"},400)
            for a in wanted:
                try: by[a],_=get_candles(a,date)
                except LiveDataError as e:
                    if "live_data_not_configured" in str(e):
                        return self.send_json({"error":str(e),
                            "message":"Live data key not set on server (DATA_API_KEY)."},503)
                    by[a]=[]  # empty/closed asset -> NO DATA, never guessed
            if not use_quota(row["username"],"checker",premium):
                return self.send_json({"error":"free_limit",
                    "message":"Free 7/day done. Premium = unlimited."},403)
            # Check mode: MTG (mtg=1, default) or Non-MTG (mtg=0 / mode text)
            raw_mtg=b.get("mtg",1)
            if isinstance(raw_mtg,str):
                raw_mtg=0 if raw_mtg.strip().lower() in ("0","non-mtg","non_mtg","nonmtg","m1") else 1
            try: mtg=max(0,min(2,int(raw_mtg)))
            except (TypeError,ValueError): mtg=1
            if str(b.get("mode","")).strip().lower() in ("non-mtg","non_mtg","nonmtg","m1"):
                mtg=0
            out=checker_mod.check_list(signals,by,mtg=mtg)
            return self.send_json({**out,"date":date,"invalid_lines":invalid,
                                   "duplicates":duplicates,"live":True})
        self.send_json({"error":"not_found"},404)

if __name__=="__main__":
    port=int(os.environ.get("PORT","8002"))
    print(f"BLUE FISH master app on :{port} live={bool(DATA_KEY)}",flush=True)
    ThreadingHTTPServer(("0.0.0.0",port),H).serve_forever()
