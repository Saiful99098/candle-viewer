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
for x in ['Account Created Successfully','Go to Login','showAuth','doRegister','doLogin','Confirm Password','Login Successful','LIVE SIGNAL','GENERATE SMARTLIST','Overall Performance','bottomnav','Confidence','candleTimer','updateCandleTimer','candle closes','ctFill']:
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
# --- 3D glass + assetFlag + SW cache bump (8-worker team) ---
import re,shutil,subprocess
css=re.search(r'<style>(.*?)</style>',html,re.S).group(1);flat=css.replace(' ','')
assert '.glass{' in flat and 'class="glass' in html
assert 'backdrop-filter:blur(' in flat,'glass blur missing'
assert '-webkit-backdrop-filter:blur(' in flat,'iOS Safari prefix missing'
assert re.search(r'perspective:|preserve-3d|translateZ\(|rotate[XY]\(',flat),'no 3D transform'
assert 'inset01px0' in flat,'top edge highlight missing'
assert 'prefers-reduced-motion' in css
assert 'navbuttonb{' in flat and 'navbutton.onb{' in flat,'3D nav chip missing'
assert html.count('assetFlags(')>=2 and html.count('assetFlagBadge(')>=4,'asset flags not used in render paths'
assert 'assetLabelHtml(x,true' in html and '<option value=' in html,'flagged select must keep raw value'
assert 'id="assetOrb"' in html and 'syncAssetOrb()' in html,'dashboard flag orb missing'
assert html.count('assetFlagBadge(')>=4,'flag badge not wired in render paths'
assert '.flag-orb{' in flat and 'border-radius:50%' in flat,'flag orb circle missing'
assert '.flag-orb::before' in css and '.flag-orb::after' in css,'flag orb gloss/rim missing'
cases={'USDMXN_otc':'🇺🇸🇲🇽','BRLUSD':'🇧🇷🇺🇸','ETHUSD':'Ξ🇺🇸','USDBDT_otc':'🇺🇸🇧🇩',
 'NZDJPY_otc':'🇳🇿🇯🇵','XXXXXX':'📊','':'📊','usdmxn-otc':'🇺🇸🇲🇽','US30':'🇺🇸','BTCUSD_otc':'₿🇺🇸'}
if shutil.which('node'):
    i=html.index('function assetFlags');k=html.index('function assetLabel(',i)
    js=html[i:k]+';console.log(JSON.stringify(Object.fromEntries((%s).map(a=>[a,assetFlag(a)]))))'%json.dumps(list(cases))
    got=json.loads(subprocess.check_output(['node','-e',js],text=True))
    assert got==cases,got
else:
    print('node absent: assetFlag presence-only check')
    for f in set(cases.values()):assert f in html,f
sw=open(os.path.join(os.path.dirname(__file__),'..','static','sw.js')).read()
m=re.search(r'bf-v(\d+)',sw)
assert m and int(m.group(1))>=9,'SW cache not bumped past bf-v8'
for x in ['skipWaiting','clients.claim','caches.delete',"'/api/'",'addAll',"'/'"]:
    assert x in sw,x
assert 'header sticky alignment fix' in css and 'z-index:40' in flat and 'overflow-x:clip' in flat,'header sticky fix missing'
assert 'env(safe-area-inset-top' in css,'header safe-area missing'
print("3D GLASS + ASSETFLAG ORBS + HEADER STICKY + SW OK")


# --- cataloger layout overflow fix (right cut / zoomed out) ---
assert 'cataloger layout overflow fix' in css
for x in ['grid-template-columns:minmax(0,1fr)','main>*,#app,.page,.glass,.authwrap{min-width:0',
          '#catCats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr))',
          '#catAssets{flex-wrap:wrap;overflow-x:hidden!important',
          '.cat-params{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))',
          '.row>button.ghost{flex:1 1 0','-webkit-text-size-adjust:100%']:
    assert x in css,x
assert 'class="cat-params"' in html and 'grid-template-columns:1fr 1fr 1fr' not in html
print("CATALOGER LAYOUT OVERFLOW OK")

# --- checker date overflow + MTG/Non-MTG mode + 3D sticker menu icons ---
assert 'checker date overflow fix' in css
for x in ['.ck-field{display:block;width:100%;min-width:0;max-width:100%}',
          '#ckDate{display:block;width:100%;max-width:100%;min-width:0;box-sizing:border-box;',
          '-webkit-appearance:none;appearance:none;text-align:left',
          '#ckDate::-webkit-date-and-time-value{text-align:left;margin:0}',
          '.ck-mode{display:grid;grid-template-columns:1fr 1fr']:
    assert x in css,x
for x in ['id="ckModeLabel"','class="ck-mode"',"setCkMode(1,this)","setCkMode(0,this)",
          'Non-MTG','M1 only','mtg:ckMtg','let ckMtg=1']:
    assert x in html,x
assert html.count('<svg viewBox="0 0 24 24"')>=21,'menu sticker SVG icons missing (5 phone + 10 PC + 6 preview)'
assert 'nav button b svg{' in css and 'nav button.on b{' in css
assert '3D sticker' in css
m=re.search(r'bf-v(\d+)',sw)
assert m and int(m.group(1))>=10,'SW cache not bumped past bf-v9'
print("CHECKER DATE + MTG/NON-MTG + STICKER MENU OK")

# --- cinematic lighting: PBR / volumetric / GI / reflections / particles / bloom ---
assert 'CINEMATIC LIGHTING' in css
for x in ['#cineFx{position:fixed;inset:0;z-index:0;overflow:hidden;pointer-events:none}',
          '#cineFx .beam{','mix-blend-mode:screen','@keyframes beamSway',
          '#cineFx .gi{','#cineFx .keylight{','#cineFx .dust{','@keyframes dustFloat',
          '--bloom:','--fresnel:','.glass::before{','.glass::after{',
          'radial-gradient(rgba(255,255,255,.020) 1px,transparent 1.4px) 0 0/7px 7px',
          'nav::after{','.chartwrap{border-radius:16px']:
    assert x in css,x
for x in ["fx.id='cineFx'",'class="beam b1"','class="gi"','class="keylight"',
          "d.className='dust'",'prefers-reduced-motion: reduce',
          'requestAnimationFrame','--gx','--lx']:
    assert x in html,x
assert html.count("className='dust'")==1 and 'i<20' in html,'particle count must stay capped'
assert 'backdrop-filter:blur(40' not in css,'no heavy blur (lag guard)'
m=re.search(r'bf-v(\d+)',sw)
assert m and int(m.group(1))>=11,'SW cache not bumped past bf-v10'
print("CINEMATIC LIGHTING PBR BLOOM VOLUMETRIC OK")

# --- AI TERMINAL: 4 engines + animated flow + agreement gate ---
def _trend(n=1440,up=True):
    out=[]
    for m in range(n):
        base=1+(m*0.0001 if up else -m*0.0001)
        o=base;c=base+0.0004 if up else base-0.0004
        out.append({"time":f"{m//60:02d}:{m%60:02d}","open":o,
                    "high":max(o,c)+0.0002,"low":min(o,c)-0.0002,"close":c})
    return out
for tf in (1,2,3,5):
    t=engine.terminal(_trend(),tf)
    assert t["signal"]=="CALL" and t["agree"]>=3 and len(t["engines"])==4,t
    assert [e["key"] for e in t["engines"]]==["msc","smc","mom","lvl"]
    assert all(e["signal"] in ("CALL","PUT","WAIT") and e["reason"] for e in t["engines"])
assert engine.terminal(_trend(up=False))["signal"]=="PUT"
flat=[{"time":f"{m//60:02d}:{m%60:02d}","open":1,"high":1.0002,"low":0.9998,"close":1}
      for m in range(240)]
tf_=engine.terminal(flat)
assert tf_["signal"]=="WAIT" and tf_["agree"]<3,tf_  # gate never forced
assert engine.terminal(flat[:10])["signal"]=="WAIT"
for x in ['id="term"','AI TERMINAL','id="engGrid"','term-ring','term-flow',
          'animateMotion','flowDash','termSpin','terminalScan()','/api/terminal',
          'ENG_SKELETON','MSC-C','SMC','Momentum','Levels',
          'Aligning next','Not financial advice',"show('term',this);terminalScan()",
          'setTermTf(5,this)','syncTermOrb()']:
    assert x in html,x
assert html.count('<animateMotion')==4,'flow dots must run card->ring (up and down)'
assert '@keyframes flowDash' in css and 'animation:termSpin' in css
m=re.search(r'bf-v(\d+)',sw)
assert m and int(m.group(1))>=12,'SW cache not bumped past bf-v11'
print("AI TERMINAL ENGINES + ANIMATED FLOW OK")

# --- SIGNAL BAR CONTRAST: CALL/PUT text must read on its own gradient ---
# regression: generic .call/.put colours made PUT red-on-red, CALL green-on-green
for x in ['#termBtn.call{','#termBtn.put{','#termBtn.wait{']:
    assert x in css,x
assert re.search(r'#termBtn\{[^}]*color:#fff',css),'termBtn base text must be white'
assert re.search(r'#termBtn\.call\{[^}]*color:#fff',css),'CALL bar text must be white'
assert re.search(r'#termBtn\.put\{[^}]*color:#fff',css),'PUT bar text must be white'
assert re.search(r'#termBtn\.wait\{[^}]*color:#2a1802',css),'WAIT bar text must stay dark on amber'
assert '#fb7185' not in css.split('#termBtn.put')[1].split('}')[0],'PUT gradient light-pink end hurts white contrast'
assert '#34d399' not in css.split('#termBtn.call')[1].split('}')[0],'CALL gradient light-green end hurts white contrast'
def _lum(hexc):
    rgb=[int(hexc[i:i+2],16)/255 for i in (1,3,5)]
    rgb=[c/12.92 if c<=0.03928 else ((c+0.055)/1.055)**2.4 for c in rgb]
    return 0.2126*rgb[0]+0.7152*rgb[1]+0.0722*rgb[2]
def _contrast(a,b):
    la,lb=_lum(a),_lum(b); hi,lo=max(la,lb),min(la,lb)
    return (hi+0.05)/(lo+0.05)
for bg in ('#065f46','#047857','#059669','#9f1239','#be123c','#e11d48'):
    assert _contrast('#ffffff',bg)>=3.0,(bg,_contrast('#ffffff',bg))  # WCAG large-text floor
assert _contrast('#2a1802','#fbbf24')>=4.5
m=re.search(r'bf-v(\d+)',sw)
assert m and int(m.group(1))>=13,'SW cache not bumped past bf-v12'
print("SIGNAL BAR CONTRAST OK")

# --- PC full-screen wide layout + Windows flag images + preview sidebar ---
assert '@media (min-width:900px)' in css and 'max-width:none' in css
assert 'grid-template-areas:"greet greet" "chart live" "stats live"' in css,'desktop dashboard grid missing'
assert '@media (min-width:1024px)' in css and 'width:264px' in css,'PC sidebar missing'
assert 'body:has(#bottomnav:not(.hide))' in css,'sidebar layout must only apply logged in'
assert 'id="assetSearch"' in html and 'function topSearchGo()' in html and 'assetList.innerHTML' in html,'topbar search not wired'
assert 'flagcdn.com/w80/' in html and 'FLAG_ISO' in html,'Windows flag images missing'
if shutil.which('node'):
    i=html.index('function assetFlags');k=html.index('function assetLabel(',i)
    js=html[i:k]+";console.log(JSON.stringify([assetFlagBadge('USDMXN_otc'),assetFlagBadge('ETHUSD'),assetFlagBadge('US30'),assetFlagBadge('XXXXXX')]))"
    badges=json.loads(subprocess.check_output(['node','-e',js],text=True))
    assert 'flagcdn.com/w80/us.png' in badges[0] and 'flagcdn.com/w80/mx.png' in badges[0],badges[0]
    assert '🇺🇸' not in badges[0] and '🇲🇽' not in badges[0],'badge must not rely on flag emoji (Windows)'
    assert 'Ξ' in badges[1] and 'flagcdn.com/w80/us.png' in badges[1],badges[1]
    assert badges[2].count('flag-orb')==1 and 'flagcdn.com/w80/us.png' in badges[2],badges[2]
    assert '📊' in badges[3],badges[3]
m=re.search(r'bf-v(\d+)',open(os.path.join(os.path.dirname(__file__),'..','static','sw.js')).read())
assert m and int(m.group(1))>=15,'SW cache not bumped past bf-v14'
print("PC WIDE LAYOUT + WINDOWS FLAGS OK")

# --- terminal history WIN/LOSS after expiry ---
import importlib.util
_spec=importlib.util.spec_from_file_location('bf_server',os.path.join(os.path.dirname(__file__),'..','server.py'))
_srv=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_srv)
from datetime import datetime,timedelta,timezone
_D=timezone(timedelta(hours=6))
def _c(t,o,c): return {"time":t,"open":o,"high":max(o,c),"low":min(o,c),"close":c}
_now=datetime(2027,1,2,17,10,30,tzinfo=_D)
# CALL wins on entry candle
assert _srv.judge_terminal([_c('17:05',10,11)],'17:05',1,'CALL',_now)=={"result":"WIN","stage":"M1"}
# CALL loses entry, wins MTG1
assert _srv.judge_terminal([_c('17:05',10,9),_c('17:06',9,10)],'17:05',1,'CALL',_now)=={"result":"WIN","stage":"MTG1"}
# PUT loses both -> LOSS MTG1
assert _srv.judge_terminal([_c('17:05',10,11),_c('17:06',11,12)],'17:05',1,'PUT',_now)=={"result":"LOSS","stage":"MTG1"}
# DOJI verbatim
assert _srv.judge_terminal([_c('17:05',10,10)],'17:05',1,'CALL',_now)=={"result":"DOJI","stage":"M1"}
# not expired yet -> PENDING; missing candle long after -> NO DATA
assert _srv.judge_terminal([_c('17:05',10,11)],'17:09',1,'CALL',_now)["result"]=="PENDING"
assert _srv.judge_terminal([], '17:00',1,'CALL',_now)=={"result":"NO DATA","stage":"M1"}
# M5 block aggregation: open of first, close of last
_m5=[_c('17:05',10,10.5),_c('17:06',10.5,10.4),_c('17:07',10.4,10.6),_c('17:08',10.6,10.7),_c('17:09',10.7,11)]
assert _srv.judge_terminal(_m5,'17:05',5,'CALL',_now)=={"result":"WIN","stage":"M1"}
for x in ['id="termHist"','Signal History','bf_term_history','/api/terminal-result','addTermHist(d)','pollTermHist']:
    assert x in html,x
print("TERMINAL HISTORY WIN/LOSS OK")

# --- PC dashboard same-to-same as website preview ---
for x in ['Signal Cataloger','SmartList','AI Filter','Live Signals','Candle Viewer','API Keys','Settings',
 'OTC LIVE','MARKET OPEN','Blue Fish Engine','AI v3 Optimized','AI SIGNAL','Blue Fish AI v3',
 'Next Signal In','Copy Signal','View Analysis','Active Assets','Signal History','Cataloger',
 'Backtest','Formatter','pcHistBody','syncPc','copySignal','EMA 20','EMA 50','Indicators']:
    assert x in html,x
assert html.count('pcmenu')>=10 and 'class="pcmenu on" data-p="dash"' in html,'PC sidebar must have preview 10 menu items'
assert '.pc-bottom' in css and '.callcard' in css and '.histtable' in css and '.pctiles' in css
print("PC PREVIEW SAME-TO-SAME OK")

# --- PC preview fidelity pass (team compare preview vs live screenshot) ---
for x in ['PC PREVIEW FIDELITY PASS','#cineFx{display:none!important}','width:300px',
 'canvas#chart{height:clamp(215px,31dvh,400px)}','id="pcFlag"','CURNAME','Mexican Peso',
 'function fmtP','function rectFlag','livebadge','topdiv','Activity','Entry',
 'emaSeries(20)','emaSeries(50)','setLineDash','roundRect','RSI (14)','Bullish Engulfing']:
    assert x in html,x
assert '🧠 AI SIGNAL' not in html and '🔔' not in html,'emoji icons must be SVG on PC preview'
m=re.search(r'bf-v(\d+)',open(os.path.join(os.path.dirname(__file__),'..','static','sw.js')).read())
assert m and int(m.group(1))>=16,'SW cache not bumped past bf-v15'
print("PC PREVIEW FIDELITY OK")

# --- sidebar premium icons + stats preview + terminal smart 1-8 + gate ---
_html=open(os.path.join(os.path.dirname(__file__),'..','static','index.html')).read()
for x in ['premium sidebar icons','.pcmenu.on b{','term-fish','sonarPulse','setFlowSpeed',
          'espark','HOLDING SIGNAL','scanBest','/api/terminal-best','engWeights','engStats',
          'toggleTermSound','maybeSound','Best alignment now','pcstat .sticon{width:52px']:
    assert x in _html, 'missing '+x
_t=engine.terminal(_trend())
assert all(len(e['spark'])>=2 for e in _t['engines']),'engine sparkline missing'
assert 'blocker' in _t
_tw=engine.terminal(_trend(),1,{'msc':9,'mom':0.1})
assert all(0.7<=e['weight']<=1.3 for e in _tw['engines']),'weights not bounded'
_m=re.search(r'bf-v(\d+)',open(os.path.join(os.path.dirname(__file__),'..','static','sw.js')).read())
assert _m and int(_m.group(1))>=17,'SW cache not bumped past bf-v16'
print("SIDEBAR ICONS + STATS PREVIEW + TERMINAL SMART OK")
