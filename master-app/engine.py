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
