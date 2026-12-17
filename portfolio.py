"""Local long/short paper ledger. No broker orders. Python 3.11+.
python portfolio.py demo
python portfolio.py watch /outside/repo/settings.json
Install moomoo-api and tzdata, run OpenD on loopback. Optional local Ollama.
Private settings fields: cash (USD), symbols (list of US. codes), daily, weekly
(decimal targets), model (Ollama name, or null for rules-only). Use a new
filename for a fresh run. Create PAUSE next to settings to halt the process.
Experimental regular-session momentum. Assumes short availability, no borrow,
interest, dividends, corporate actions or margin calls. No forced close.
Daily/weekly figures use last observed equity, including partial periods.
"""
import datetime as dt
import json
import math
import os
import pathlib
import sys
import time
from paper import NY, review


def initial(c):
    if not (math.isfinite(c['cash']) and c['cash'] > 0 and c['symbols']
            and all(s.startswith('US.') for s in c['symbols'])
            and len(set(c['symbols'])) == len(c['symbols'])):
        raise ValueError('check settings')
    return dict(config=c, cash=c['cash'], positions={}, history={}, trades=[],
                days={}, peak=c['cash'], drawdown=0, stamp='', halted=False)


def stats(b):
    days=b['days']
    base=b['config']['cash']
    weekly={}
    daily={}
    prior=base
    for day,equity in days.items():
        week=dt.date.fromisoformat(day).strftime('%G-W%V')
        weekly.setdefault(week,prior)
        daily[day]=equity/prior-1
        prior=equity
    ends={dt.date.fromisoformat(d).strftime('%G-W%V'):v for d,v in days.items()}
    return dict(equity=prior,total=prior/base-1,max_drawdown=b['drawdown'],
                daily=daily,weekly={w:ends[w]/v-1 for w,v in weekly.items()})


def step(b,stamp,prices,gate):
    c=b['config']
    if stamp<=b['stamp']:
        return
    if set(prices)!=set(c['symbols']) or not all(math.isfinite(p) and p>0 for p in prices.values()):
        raise ValueError('invalid batch')
    day=stamp[:10]
    if day!=b['stamp'][:10]:
        b.update(history={},halted=False,opening=stats(b)['equity'])
    b['stamp']=stamp
    pos=b['positions']
    def equity():
        return b['cash']+sum(prices[s]*v[0] for s,v in pos.items())
    def fill(s,q,reason):
        px=prices[s]*(1+math.copysign(.0005,q))
        b['cash']-=q*px
        b['trades'].append([stamp,s,q,px,reason])
        if s in pos:
            del pos[s]
        else:
            pos[s]=[q,px]
    if equity()<=.98*b['opening']:
        b['halted']=True
    closed=set()
    for s,(q,p) in list(pos.items()):
        change=(prices[s]/p-1)*(1 if q>0 else -1)
        if b['halted'] or change<=-.01 or change>=.02:
            fill(s,-q,'daily halt' if b['halted'] else 'exit')
            closed.add(s)
    for s in c['symbols']:
        p=prices[s]
        h=b['history'][s]=(b['history'].get(s,[])+[p])[-10:]
        if b['halted'] or s in pos or s in closed or len(h)<10:
            continue
        momentum=p/h[0]-1
        if abs(momentum)<.003:
            continue
        sign=1 if momentum>0 else -1
        gross=sum(abs(v[0])*prices[k] for k,v in pos.items())
        budget=min(.15*equity(),.60*equity()-gross)
        qty=int(budget/(p*1.0005))
        if qty>0 and gate(s,sign,h):
            fill(s,sign*qty,'entry')
    nav=equity()
    b['days'][day]=nav
    b['peak']=max(nav,b['peak'])
    b['drawdown']=max(b['drawdown'],1-nav/b['peak'])


def show(b):
    r=stats(b)
    for k in ('daily','weekly'):
        key,v=list(r[k].items())[-1]
        r[k]=[key,round(v,6),v>=b['config'][k]]
    print(json.dumps(dict(r,stamp=b['stamp'],positions=b['positions'],fills=len(b['trades']),
                          halted=b['halted'])),flush=True)


def watch(path):
    import moomoo as m
    c=json.loads(path.read_text())
    out=path.with_name(path.name+'.ledger.json')
    b=json.loads(out.read_text()) if out.exists() else initial(c)
    if b['config']!=c:
        raise ValueError('settings changed, use a new filename')
    pause=path.parent/'PAUSE'
    ctx=m.OpenQuoteContext(host='127.0.0.1',port=11111)
    try:
        while not pause.exists():
            now=dt.datetime.now(NY)
            if now.weekday()<5 and dt.time(9,30)<=now.time()<dt.time(16):
                try:
                    ok,rows=ctx.get_market_snapshot(c['symbols'])
                    if ok!=m.RET_OK:
                        raise ValueError('OpenD snapshot unavailable')
                    prices={}
                    for row in rows.itertuples():
                        t=dt.datetime.fromisoformat(str(row.update_time)).replace(tzinfo=NY)
                        if row.suspension or not 0<=(now-t).total_seconds()<=60:
                            raise ValueError('stale or suspended')
                        prices[row.code]=float(row.last_price)
                    if set(prices)!=set(c['symbols']):
                        raise ValueError('incomplete batch')
                except Exception as exc:
                    print('Skipped snapshot:',type(exc).__name__,flush=True)
                    time.sleep(30)
                    continue
                def gate(symbol,sign,h):
                    if not c['model']:
                        return True
                    try:
                        ok=review(c['model'],h if sign>0 else [1/x for x in h])
                        return ok and (dt.datetime.now(NY)-now).total_seconds()<20
                    except Exception:
                        print('Model unavailable, veto',symbol,flush=True)
                        return False
                if b['stamp'] and (now-dt.datetime.fromisoformat(b['stamp'])).total_seconds()>120:
                    b['history']={}
                step(b,now.isoformat(),prices,gate)
                tmp=out.with_suffix('.tmp')
                tmp.write_text(json.dumps(b,allow_nan=False))
                os.replace(tmp,out)
                show(b)
                if stats(b)['equity']<=0:
                    break
            time.sleep(30)
    finally:
        ctx.close()


def demo():
    b=initial(dict(cash=20000,symbols=['US.TEST1','US.TEST2'],daily=.02,weekly=.04,model=None))
    for i in range(10):
        step(b,f'2026-01-02T10:{i:02}',{'US.TEST1':100+i*.1,'US.TEST2':100-i*.1},lambda *_:True)
    assert b['positions']['US.TEST1'][0]>0>b['positions']['US.TEST2'][0]
    step(b,b['stamp'],{},None)
    assert len(b['trades'])==2
    step(b,'2026-01-02T10:11',{'US.TEST1':90,'US.TEST2':110},None)
    assert b['halted'] and not b['positions'] and len(b['trades'])==4
    step(b,'2026-01-05T10:00',{'US.TEST1':90,'US.TEST2':110},None)
    assert not b['halted'] and len(stats(b)['weekly'])==2
    assert stats(b)['daily']['2026-01-05']==0
    show(b)


if __name__=='__main__':
    if sys.argv[1:]==['demo']:
        demo()
    elif len(sys.argv)==3 and sys.argv[1]=='watch':
        watch(pathlib.Path(sys.argv[2]))
    else:
        print(__doc__)
