"""Offline demo: python paper.py
Watch: pip install moomoo-api && python paper.py /private/rules.json
Run OpenD on localhost:11111 and Ollama locally with your chosen model.
Example private JSON (fictional demo only, replace all values):
{"symbol":"US.TEST","entry":100,"target":105,"stop":95,"cap":110,"model":"your-model"}
One simulated share, one cycle per state file. Stop by creating PAUSE beside
the config. Restart with the same file to resume. No broker orders or balances.
Only regular session snapshots are intended. No exchange calendar, bid/ask,
fees, fill guarantees or slippage model. Keep config and state outside Git.
"""
import datetime as dt
import json
import math
import pathlib
import sqlite3
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def decide(state, price, rules, approve):
    if not math.isfinite(price) or price <= 0:
        raise ValueError("invalid quote")
    if state == "OPEN":
        if price <= rules["stop"]:
            return "STOP"
        if price >= rules["target"]:
            return "TARGET"
    if state == "FLAT" and rules["stop"] < price <= min(rules["entry"], rules["cap"]):
        if approve() is True:
            return "BUY"
    return "WAIT"


def review(model, prices):
    if len(prices) < 10:
        return False
    payload = dict(model=model, stream=False, format="json",
                   prompt="Review these ten recent simulated entry samples oldest first. "
                   "Veto falling trends or uncertainty. Return JSON with boolean approve. "
                   + json.dumps(prices))
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                 json.dumps(payload).encode(), {"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(json.load(response)["response"])["approve"] is True


def quote(ctx, symbol):
    status, data = ctx.get_market_snapshot([symbol])
    if status != 0 or len(data) != 1:
        raise RuntimeError("snapshot unavailable")
    row = data.iloc[0]
    stamp = dt.datetime.fromisoformat(str(row.update_time)).replace(tzinfo=NY)
    now = dt.datetime.now(NY)
    if (row.code != symbol or row.suspension or now.weekday() >= 5 or
        not dt.time(9,30) <= now.time() < dt.time(16) or
        not 0 <= (now-stamp).total_seconds() <= 60):
        raise RuntimeError("closed, stale or suspended")
    price = float(row.last_price)
    if not math.isfinite(price) or price <= 0:
        raise ValueError("bad price")
    return stamp.isoformat(), price


def tick(db, stamp, price, rules, approve):
    with db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT state,stamp FROM ledger ORDER BY rowid DESC LIMIT 1").fetchone()
        if last and stamp <= last[1]:
            return "DUPLICATE"
        state = last[0] if last else "FLAT"
        action = decide(state, price, rules, approve)
        state = {"BUY":"OPEN","STOP":"DONE","TARGET":"DONE"}.get(action,state)
        db.execute("INSERT INTO ledger VALUES(?,?,?,?)",(stamp,price,action,state))
        return action


def setup(db, rules):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS ledger(stamp TEXT UNIQUE,price REAL,action TEXT,state TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY,settings TEXT)")
        settings = json.dumps(rules,sort_keys=True)
        db.execute("INSERT OR IGNORE INTO config VALUES(1,?)",(settings,))
        if db.execute("SELECT settings FROM config WHERE id=1").fetchone()[0] != settings:
            raise ValueError("use a new config filename for different rules")


def run(path):
    import moomoo
    r = json.loads(path.read_text(encoding="utf8"))
    if not (r["symbol"].startswith("US.") and 0 < r["stop"] < r["entry"] < r["target"]
            and 0 < r["cap"] and all(math.isfinite(r[k]) for k in ("stop","entry","target","cap"))):
        raise ValueError("invalid rules")
    db = sqlite3.connect(str(path)+".sqlite")
    setup(db,r)
    ctx = moomoo.OpenQuoteContext(host="127.0.0.1",port=11111)
    history = []
    pause = path.parent/"PAUSE"
    try:
        while not pause.exists():
            try:
                stamp, price = quote(ctx,r["symbol"])
                if not history or stamp > history[-1][0]:
                    history = (history+[(stamp,price)])[-10:]
                def approve():
                    ok = review(r["model"],[p for _,p in history])
                    age = dt.datetime.now(NY)-dt.datetime.fromisoformat(stamp)
                    return ok and age.total_seconds() <= 60 and not pause.exists()
                print(stamp,price,tick(db,stamp,price,r,approve),flush=True)
            except sqlite3.Error:
                raise
            except Exception as exc:
                history.clear()
                print("Skipped sample",type(exc).__name__,flush=True)
            time.sleep(15)
    finally:
        ctx.close()
        db.close()


def demo():
    db = sqlite3.connect(":memory:")
    r = dict(stop=95,entry=100,target=105,cap=110)
    setup(db,r)
    def check(actual,expected):
        if actual != expected:
            raise AssertionError((actual,expected))
        print(actual)
    for stamp,p,ok,expected in [("1",101,True,"WAIT"),("2",99,False,"WAIT"),
                               ("3",99,True,"BUY"),("3",94,False,"DUPLICATE"),
                               ("4",94,False,"STOP"),("5",99,True,"WAIT")]:
        check(tick(db,stamp,p,r,lambda:ok),expected)
    check(decide("OPEN",106,r,None),"TARGET")
    check(decide("FLAT",99,dict(r,cap=98),lambda:True),"WAIT")
    db.close()


if __name__ == "__main__":
    demo() if len(sys.argv)==1 else run(pathlib.Path(sys.argv[1]))
