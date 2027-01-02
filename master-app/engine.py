"""Signal engine: cataloger patterns (own implementation, SIO-style concepts).

Patterns implemented from public trading concepts, not copied code:
- MHI: majority colour of previous 3 candles -> opposite/next entry logic
- Three Musketeers: three same-colour candles -> continuation/reversal vote
- Colour-sequence cataloger: repeat of colour pattern at same minute on prior days
- Trend/EMA + MSC-C multi-window agreement (LittleMatrix own method)
- Confluence: weighted vote of all patterns
Candles: list of dicts {time:'HH:MM', open, high, low, close} sorted.
"""
from __future__ import annotations
import math
from collections import defaultdict

def colour(c):
    return 1 if c["close"] > c["open"] else (-1 if c["close"] < c["open"] else 0)

def ema(vals, period):
    if not vals: return []
    k = 2/(period+1); out=[vals[0]]
    for v in vals[1:]: out.append(v*k+out[-1]*(1-k))
    return out

def rsi(closes, period=14):
    if len(closes) <= period: return 50.0
    gains=losses=0.0
    for i in range(-period,0):
        d=closes[i]-closes[i-1]
        gains+=max(d,0); losses+=max(-d,0)
    if gains==0 and losses==0: return 50.0
    if losses==0: return 100.0
    rs=(gains/period)/(losses/period)
    return 100-100/(1+rs)

def msc_score(candles):
    """MSC-C live: multi-scale trend coherence over last 60 + RSI/BB fade."""
    if len(candles)<10: return 0.0, {}
    closes=[c["close"] for c in candles[-60:]]
    votes=[]
    for w in (5,10,15,30,60):
        seg=closes[-w:] if len(closes)>=w else closes
        votes.append(1 if seg[-1]>seg[0] else (-1 if seg[-1]<seg[0] else 0))
    multi=sum(votes)/len(votes)
    coherence=abs(multi)
    score=0.7*multi+0.3*multi*coherence
    r=rsi(closes)
    if r>70: score-=0.35
    elif r<30: score+=0.35
    mean=sum(closes)/len(closes)
    sd=math.sqrt(sum((x-mean)**2 for x in closes)/len(closes)) or 1e-12
    z=(closes[-1]-mean)/sd
    if z>1.5: score-=0.35
    elif z<-1.5: score+=0.35
    return max(-1,min(1,score)), {"rsi":round(r,1),"z":round(z,2),"multi":round(multi,2)}

def live_signal(candles):
    score,info=msc_score(candles)
    if abs(score)<0.35:
        return {"signal":None,"score":round(score,3),"confidence":round(50+abs(score)*35),"info":info}
    return {"signal":"CALL" if score>0 else "PUT","score":round(score,3),
            "confidence":min(96,round(65+abs(score)*35)),"info":info}

def pattern_votes(history_by_day, minute_idx):
    """history_by_day: list of day candle lists (prior days only).
    Vote for direction at minute_idx using cataloger patterns."""
    votes=defaultdict(float); detail={}
    # Colour-sequence / same-minute agreement (cataloger core)
    same=[colour(d[minute_idx]) for d in history_by_day if minute_idx < len(d)]
    same=[s for s in same if s!=0]
    if same:
        v=sum(same)/len(same); votes["cataloger"]=v*2.0; detail["cataloger"]=round(v,2)
    # MHI + Three Musketeers on each prior day's preceding 3 candles
    mhi=[]; musk=[]
    for d in history_by_day:
        if minute_idx>=3 and minute_idx < len(d):
            prev=[colour(x) for x in d[minute_idx-3:minute_idx]]
            if all(p!=0 for p in prev):
                maj=1 if sum(prev)>0 else -1
                mhi.append(maj)  # majority continuation vote
                if len(set(prev))==1: musk.append(-prev[0])  # exhaustion reversal
    if mhi: votes["mhi"]=sum(mhi)/len(mhi)*1.0; detail["mhi"]=round(sum(mhi)/len(mhi),2)
    if musk: votes["musketeers"]=sum(musk)/len(musk)*0.8; detail["musketeers"]=round(sum(musk)/len(musk),2)
    # MSC-C trend windows around same minute on prior days
    trend=[]
    for d in history_by_day:
        for w in (15,30,60,120,240):
            a=max(0,minute_idx-w//2); b=min(len(d),minute_idx+w//2)
            if b-a>=5:
                trend.append(1 if d[b-1]["close"]>d[a]["open"] else -1)
    if trend: votes["msc"]=sum(trend)/len(trend)*1.5; detail["msc"]=round(sum(trend)/len(trend),2)
    total=sum(votes.values()); denom=sum(abs(v) for v in votes.values()) or 1
    return total/denom, detail  # -1..1 confluence

def cataloger(candles_by_asset_day, assets, winrate=80, gale=1, max_per_hour=6, max_per_asset=7):
    """candles_by_asset_day: {asset: [day1_candles, day2_candles,...]} prior days.
    Returns ranked signal list for target day (unseen)."""
    # agreement bar calibrated like bot V2: typed% -> effective
    days=max((len(v) for v in candles_by_asset_day.values()), default=0)
    eff=50+(winrate-50)*0.7-max(0,days-8)*0.4
    bar=eff/100.0
    pool=[]
    for asset in assets:
        hist=[d for d in candles_by_asset_day.get(asset,[]) if d]
        if not hist: continue
        minutes=min(len(d) for d in hist)
        if minutes<4: continue
        for m in range(3,minutes):
            score,detail=pattern_votes(hist,m)
            if abs(score)>=bar:
                hh,mm=divmod(m,60)
                direction="CALL" if score>0 else "PUT"
                want=1 if score>0 else -1
                pool.append({"asset":asset,"time":f"{hh:02d}:{mm:02d}",
                             "direction":direction,
                             "score":round(abs(score),3),
                             "confidence":round(abs(score)*100),
                             "patterns":[k for k,v in detail.items() if v*want>0],
                             "gale":gale,"detail":detail})
    pool.sort(key=lambda x:-x["score"])
    out=[]; per_hour=defaultdict(int); per_asset=defaultdict(int); used=[]
    for s in pool:
        h=s["time"][:2]
        if per_hour[h]>=max_per_hour or per_asset[s["asset"]]>=max_per_asset: continue
        mins=int(s["time"][:2])*60+int(s["time"][3:])
        if any(s["asset"]==a and abs(mins-t)<15 for a,t in used): continue
        out.append(s); per_hour[h]+=1; per_asset[s["asset"]]+=1; used.append((s["asset"],mins))
    out.sort(key=lambda x:x["time"])
    text="\n".join(f"{s['asset'].replace('_otc','-OTC')},{s['time']} M1 {s['direction']}" for s in out)
    return {"signals":out,"pool":len(pool),"effective_bar":round(eff,1),"days":days,
            "call":sum(s["direction"]=="CALL" for s in out),
            "put":sum(s["direction"]=="PUT" for s in out),"text":text}

def _clamp(x): return max(-1.0,min(1.0,x))
def _dir(score,bar=0.22):
    return "CALL" if score>=bar else ("PUT" if score<=-bar else "WAIT")
def _eng(key,name,sub,tags,score,reason,spark=None):
    score=_clamp(score)
    sp=[round(float(x),6) for x in (spark or [])][-24:]
    return {"key":key,"name":name,"sub":sub,"tags":tags,"signal":_dir(score),
            "score":round(score,3),"confidence":round(50+abs(score)*46),
            "reason":reason,"spark":sp}

def aggregate_tf(candles,tf):
    """Resample 1m candles into tf-minute buckets aligned to clock minute."""
    if tf<=1: return candles
    out=[];cur=None;bucket=None
    for c in candles:
        try: hh,mm=map(int,str(c["time"]).split(":")[:2])
        except Exception: continue
        b=(hh*60+mm)//tf
        if b!=bucket:
            if cur: out.append(cur)
            bucket=b;cur=dict(c)
        else:
            cur["high"]=max(cur["high"],c["high"]);cur["low"]=min(cur["low"],c["low"])
            cur["close"]=c["close"]
    if cur: out.append(cur)
    return out

def _swings(cs,n=2):
    hi=[];lo=[]
    for i in range(n,len(cs)-n):
        if all(cs[i]["high"]>=cs[j]["high"] for j in range(i-n,i+n+1) if j!=i): hi.append((i,cs[i]["high"]))
        if all(cs[i]["low"]<=cs[j]["low"] for j in range(i-n,i+n+1) if j!=i): lo.append((i,cs[i]["low"]))
    return hi,lo

def terminal(candles,tf=1,weights=None):
    """AI Terminal: 4 independent engines on live candles + agreement gate.
    Own implementation of public concepts (MSC-C own method; SMC FVG/OB/BOS;
    RSI/MFI/BB/ATR momentum; swing S/R + liquidity sweep + EMA levels).
    Quality gate never forced: final WAIT unless >=3 engines agree."""
    cs=aggregate_tf(candles,tf)[-240:]
    if len(cs)<30:
        return {"signal":"WAIT","agreement":0,"agree":0,"engines":[],
                "reason":"Not enough live candles yet"}
    closes=[c["close"] for c in cs];price=closes[-1]
    _e20=ema(closes,20)
    spark_msc=closes[-24:]
    _cum=0.0;spark_smc=[]
    for c in cs[-24:]:
        _cum+=c["close"]-c["open"];spark_smc.append(_cum)
    spark_mom=[closes[i]-closes[i-1] if i else 0.0 for i in range(max(0,len(closes)-24),len(closes))]
    spark_lvl=[closes[i]-_e20[i] for i in range(max(0,len(closes)-24),len(closes))]
    rng=(max(c["high"] for c in cs[-60:])-min(c["low"] for c in cs[-60:])) or 1e-12
    engines=[]
    # 1) MSC-C Trend — multi-window coherence (15/30/60/120)
    votes={}
    for w in (15,30,60,120):
        seg=closes[-w:] if len(closes)>=w else closes
        votes[w]=1 if seg[-1]>seg[0] else (-1 if seg[-1]<seg[0] else 0)
    msc,_info=msc_score(cs)
    engines.append(_eng("msc","MSC-C","Trend · multi-window coherence",
        ["15m","30m","60m","120m"],0.65*msc+0.35*(sum(votes.values())/4),
        "Windows "+" ".join(f"{w}m:{'▲' if v>0 else '▼' if v<0 else '—'}" for w,v in votes.items()),spark_msc))
    # 2) SMC Structure — FVG + order block + BOS/CHoCH
    fvg=0.0
    for i in range(max(2,len(cs)-12),len(cs)):
        if cs[i]["low"]>cs[i-2]["high"]: fvg+=1   # bullish gap
        if cs[i]["high"]<cs[i-2]["low"]: fvg-=1   # bearish gap
    fvg=_clamp(fvg/2)
    ob=0.0
    avg_body=sum(abs(c["close"]-c["open"]) for c in cs[-20:])/len(cs[-20:]) or 1e-12
    for i in range(len(cs)-1,max(0,len(cs)-16),-1):
        body=abs(cs[i]["close"]-cs[i]["open"])
        if body>=0.9*avg_body:  # impulse candle; prior opposite candle = OB
            ob=1.0 if cs[i]["close"]>cs[i]["open"] else -1.0;break
    hi,lo=_swings(cs)
    bos=0.0
    if hi and price>hi[-1][1]: bos=1.0
    elif lo and price<lo[-1][1]: bos=-1.0
    elif hi and lo:  # position inside last swing range
        bos=_clamp(((price-lo[-1][1])/max(hi[-1][1]-lo[-1][1],1e-12)-0.5)*1.2)
    engines.append(_eng("smc","SMC","Structure · FVG · OB · BOS",
        ["FVG","OB","BOS","CHoCH"],0.4*fvg+0.3*ob+0.3*bos,
        f"FVG {'bullish' if fvg>0 else 'bearish' if fvg<0 else 'none'} · OB {'demand' if ob>0 else 'supply' if ob<0 else '—'} · {'BOS up' if bos>=1 else 'BOS down' if bos<=-1 else 'inside range'}",spark_smc))
    # 3) Momentum — RSI + MFI + Bollinger position + ATR expansion
    r=rsi(closes)
    pos=neg=0.0
    for i in range(max(1,len(cs)-14),len(cs)):
        tp=(cs[i]["high"]+cs[i]["low"]+cs[i]["close"])/3
        ptp=(cs[i-1]["high"]+cs[i-1]["low"]+cs[i-1]["close"])/3
        flow=tp*max(cs[i]["high"]-cs[i]["low"],1e-12)
        if tp>ptp: pos+=flow
        elif tp<ptp: neg+=flow
    mfi=50.0 if pos==0 and neg==0 else (100.0 if neg==0 else 100-100/(1+pos/neg))
    mean=sum(closes[-20:])/len(closes[-20:])
    sd=math.sqrt(sum((x-mean)**2 for x in closes[-20:])/len(closes[-20:])) or 1e-12
    z=(price-mean)/sd
    atr=sum(max(cs[i]["high"],cs[i-1]["close"])-min(cs[i]["low"],cs[i-1]["close"])
            for i in range(len(cs)-14,len(cs)))/14
    atr_base=sum(max(cs[i]["high"],cs[i-1]["close"])-min(cs[i]["low"],cs[i-1]["close"])
                 for i in range(max(1,len(cs)-60),len(cs)-14))/max(1,len(cs)-14-max(1,len(cs)-60))
    mom=_clamp(0.35*_clamp((r-50)/25)+0.35*_clamp((mfi-50)/25)
               -0.3*_clamp(z/2))  # BB extreme fades
    if r>72 or mfi>80: mom-=0.25
    if r<28 or mfi<20: mom+=0.25
    engines.append(_eng("mom","Momentum","RSI · money flow · volatility",
        ["RSI","MFI","BB","ATR"],mom,
        f"RSI {r:.0f} · MFI {mfi:.0f} · BB z {z:+.1f} · ATR {'expanding' if atr>atr_base else 'quiet'}",spark_mom))
    # 4) Levels — swing support/resistance + liquidity sweep + EMA
    lvl=0.0;notes=[]
    if hi and lo:
        sup,res=lo[-1][1],hi[-1][1];span=max(res-sup,1e-12)
        d_sup=(price-sup)/span;d_res=(res-price)/span
        if d_sup<0.18: lvl+=0.55;notes.append("near support")
        if d_res<0.18: lvl-=0.55;notes.append("near resistance")
        # liquidity sweep: wick beyond swing, close back inside (last 3)
        for c in cs[-3:]:
            if c["low"]<sup and c["close"]>sup: lvl+=0.5;notes.append("sell-side sweep")
            if c["high"]>res and c["close"]<res: lvl-=0.5;notes.append("buy-side sweep")
    e50=ema(closes,50)[-1];e200=ema(closes,min(200,len(closes)))[-1]
    lvl+=0.3*(1 if price>e50 else -1 if price<e50 else 0)+0.2*(1 if e50>e200 else -1 if e50<e200 else 0)
    notes.append("above EMA50" if price>e50 else "below EMA50")
    engines.append(_eng("lvl","Levels","Support · resistance · liquidity",
        ["Sup","Res","Liq","EMA"],lvl," · ".join(notes),spark_lvl))
    # agreement gate — never forced
    calls=sum(e["signal"]=="CALL" for e in engines)
    puts=sum(e["signal"]=="PUT" for e in engines)
    agree=max(calls,puts)
    wts={}
    for e in engines:
        try: w=float((weights or {}).get(e["key"],1.0))
        except Exception: w=1.0
        wts[e["key"]]=max(0.7,min(1.3,w));e["weight"]=round(wts[e["key"]],2)
    total=sum(e["score"]*wts[e["key"]] for e in engines)
    weight=sum(abs(e["score"])*wts[e["key"]] for e in engines) or 1
    agreement=round(abs(total)/weight*100)
    mom_e=next(e for e in engines if e["key"]=="mom")
    lead="CALL" if calls>puts else "PUT"
    mom_ok=mom_e["score"]*(1 if lead=="CALL" else -1)>=0.20
    if agree>=3 and mom_ok and abs(total)/sum(wts.values())>=0.22:
        signal="CALL" if calls>puts else "PUT"
        confidence=min(96,round(58+agreement*0.38))
        reason=f"{agree} of 4 engines agree"
    else:
        signal="WAIT";confidence=round(40+agreement*0.3)
        reason=("Momentum not aligned — quality gate holding signal"
                if agree>=3 and not mom_ok else
                "Engines not aligned — waiting for agreement")
    # blocker: engine(s) holding the signal back (opposite vote, else WAIT)
    if signal in ("CALL","PUT"):
        blockers=[e for e in engines if e["signal"] not in (signal,"WAIT")]
    else:
        lead="CALL" if calls>=puts else "PUT"
        blockers=[e for e in engines if e["signal"]!=lead]
    blocker=None
    if blockers:
        b=max(blockers,key=lambda e:abs(e["score"]))
        blocker={"key":b["key"],"name":b["name"],"signal":b["signal"],"reason":b["reason"]}
        if signal=="WAIT":
            reason=(f"{b['name']} {b['signal']} — {b['reason']}; "
                    "waiting for agreement")
    return {"signal":signal,"confidence":confidence,"agreement":agreement,
            "agree":agree,"calls":calls,"puts":puts,"engines":engines,
            "reason":reason,"price":price,"tf":tf,"blocker":blocker}

def check_list(signals, candles_by_asset):
    """signals: [{asset,time,direction}]; candles_by_asset {asset:[candles target day]}
    MTG1 aware. DOJI verbatim."""
    results=[]; win=loss=doji=nodata=0
    for s in signals:
        candles=candles_by_asset.get(s["asset"],[])
        idx={c["time"]:i for i,c in enumerate(candles)}
        i=idx.get(s["time"])
        if i is None: results.append({**s,"result":"NO DATA"}); nodata+=1; continue
        res=None
        for j in (i,i+1):
            if j>=len(candles): break
            col=colour(candles[j])
            if col==0: res="DOJI"; break
            want=1 if s["direction"]=="CALL" else -1
            if col==want: res="WIN"; break
            res="LOSS"
        results.append({**s,"result":res})
        win+=res=="WIN"; loss+=res=="LOSS"; doji+=res=="DOJI"
    acc=round(100*win/(win+loss),1) if win+loss else 0
    return {"results":results,"win":win,"loss":loss,"doji":doji,"nodata":nodata,"accuracy":acc}
