import os,sys,json,threading,time,urllib.request,urllib.error
sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..'))
os.environ.update(APP_DB_PATH='bf-test-tmp.db',ADMIN_PASSWORD='test-admin',APP_SECRET='t')
try: os.remove('bf-test-tmp.db')
except FileNotFoundError: pass
import engine, server
# mock LIVE upstream (no demo fallback exists anymore)
server.DATA_KEY='test-key'
def fake_fetch(path):
    if path.startswith('/api/assets'):
        return {"assets":["USDMXN_otc","BRLUSD_otc","AUDCAD","EURUSD","BTCUSD_otc","ETHUSD_otc"]}
    if path.startswith('/api/payouts'): return {"payouts":[{"asset":"USDMXN_otc","payout":92}]}
    if 'asset=AUDCAD' in path: return {"asset":"AUDCAD","candles":[]}  # closed/empty
    return {"asset":"USDMXN_otc","candles":candles()}
server.fetch_json=fake_fetch
from http.server import ThreadingHTTPServer

def candles(n=1440,up=True):
    return [{"time":f"{m//60:02d}:{m%60:02d}","open":1+m*0.0001,"high":1.001+m*0.0001,
             "low":0.999+m*0.0001,"close":1.0005+m*0.0001} for m in range(n)]

# engine
assert engine.live_signal(candles(60))["signal"] in ("CALL",None)
hist={"USDMXN_otc":[candles() for _ in range(7)]}
r=engine.cataloger(hist,["USDMXN_otc"],winrate=80)
assert r["days"]==7 and isinstance(r["signals"],list)
chk=engine.check_list([{"asset":"USDMXN_otc","time":"10:15","direction":"CALL"}],
                      {"USDMXN_otc":candles()})
assert chk["win"]==1 and chk["accuracy"]==100

# server HTTP flow
srv=ThreadingHTTPServer(("127.0.0.1",18099),server.H)
threading.Thread(target=srv.serve_forever,daemon=True).start(); time.sleep(.3)
def req(p,m='GET',b=None,h=None):
    r=urllib.request.Request('http://127.0.0.1:18099'+p,method=m,
        data=json.dumps(b).encode() if b is not None else None,
        headers={'Content-Type':'application/json',**(h or {})})
    try:
        with urllib.request.urlopen(r) as x: return x.status,json.loads(x.read())
    except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
assert req('/health')[1]['ok']
code,reg=req('/api/auth/register','POST',{"username":"saiful","password":"secret1"})
assert code==201 and reg['message']=='account_created',reg
tok={'Authorization':'Bearer '+reg['token']}
assert req('/api/me',h=tok)[1]['premium'] is False
assert req('/api/auth/login','POST',{"username":"saiful","password":"wrong"})[0]==401
code,log=req('/api/auth/login','POST',{"username":" Saiful ","password":"secret1"})
assert code==200 and log['token'],log
assert req('/api/auth/register','POST',{"username":"saiful","password":"secret1"})[0]==409
html=open(os.path.join(os.path.dirname(__file__),'..','static','index.html')).read()
for x in ['Account Created Successfully','Go to Login','showAuth','doRegister','doLogin','Confirm Password','Login Successful','LIVE SIGNAL','GENERATE SMARTLIST','Overall Performance','bottomnav','CONFIDENCE','candleTimer','updateCandleTimer','candle closes','ctFill']:
    assert x in html,x
for x in ['id="catCats"',"setCat('OTC',this)","setCat('FOREX',this)","setCat('CRYPTO',this)",
          'renderCatAssets','toggleAsset','selectedAssets','catCount','skipped_assets']:
    assert x in html,x
# all-empty assets: friendly 503, no quota burned
code,cat=req('/api/cataloger','POST',{"assets":["AUDCAD"],"days":7,"winrate":80},tok)
assert code==503 and cat['skipped_assets']==["AUDCAD"],cat
# empty AUDCAD skipped, other asset still generates (quota use #1)
code,cat=req('/api/cataloger','POST',{"assets":["AUDCAD","USDMXN_otc"],"days":7,"winrate":80},tok)
assert code==200 and 'signals' in cat,cat
assert cat['skipped_assets']==["AUDCAD"] and cat['assets_used']==["USDMXN_otc"],cat
# free limit: 6 more ok (7 total), 8th blocked
for _ in range(6): assert req('/api/cataloger','POST',{"assets":["USDMXN_otc"]},tok)[0]==200
assert req('/api/cataloger','POST',{"assets":["USDMXN_otc"]},tok)[0]==403
# admin grant premium -> unlimited
assert req('/api/admin/grant','POST',{"username":"saiful","days":30},
           {'X-Admin-Password':'test-admin'})[0]==200
assert req('/api/me',h=tok)[1]['premium'] is True
assert req('/api/cataloger','POST',{"assets":["USDMXN_otc"]},tok)[0]==200
assert req('/api/live-signal?asset=USDMXN_otc',h=tok)[0]==200
assert req('/api/me')[0]==401
srv.shutdown()
print("ALL TESTS PASS")

assert 'DEMO' not in html
print("PREMIUM UI + LIVE-ONLY OK")
