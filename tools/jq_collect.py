#!/usr/bin/env python3
"""Collect every artifact JoinQuant exposes for one backtest."""
import json, os, sys, time
import urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from jq_api import get, BT, BASE

OUT = os.path.join('data', BT)
RAW = os.path.join(OUT, 'raw')
os.makedirs(RAW, exist_ok=True)

def save(name, obj):
    p = os.path.join(RAW, name)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    return p

def brief(label, path, extra=""):
    print(f"  {label:<14} -> {path}  {extra}")

print("== single-shot endpoints")
src = get('/algorithm/backtest/source', {'backtestId': BT})
code = (src.get('data') or {}).get('source') or ''
open(os.path.join(RAW, 'strategy.py'), 'w', encoding='utf-8').write(code)
brief('source', 'raw/strategy.py', f'{len(code)} chars, {code.count(chr(10))+1} lines')
save('source.json', src)

stats = get('/algorithm/backtest/stats', {'backtestId': BT}); save('stats.json', stats)
brief('stats', 'raw/stats.json', f"{len((stats.get('data') or {}))} fields")
risk = get('/algorithm/backtest/risk', {'backtestId': BT}); save('risk.json', risk)
brief('risk', 'raw/risk.json', f"keys={list(((risk.get('data') or {{}}).get('risk') or {{}}).keys())}")
prof = get('/algorithm/backtest/profile', {'backtestId': BT}); save('profile.json', prof)
brief('profile', 'raw/profile.json', f"len={len((prof.get('data') or {{}}).get('profile') or '')}")
err = get('/algorithm/backtest/error', {'backtestId': BT}); save('error.json', err)
brief('error', 'raw/error.json', f"{len((err.get('data') or {{}}).get('logArr') or [])} entries")
rt = get('/algorithm/backtest/runTimeInfo', {'backtestId': BT, 'ajax':1}); save('runTimeInfo.json', rt)
d = rt.get('data') or {}
brief('runTimeInfo', 'raw/runTimeInfo.json', f"{d.get('startTime')} .. {d.get('endTime')}")

print("== result series (paged)")
offset = urec = 0
chunks = []
while True:
    r = get('/algorithm/backtest/result', {'backtestId': BT, 'offset': offset, 'userRecordOffset': urec})
    data = r.get('data') or {}
    res = data.get('result') or {}
    chunks.append(r)
    n = len(((res.get('overallReturn') or {}).get('time')) or [])
    print(f"  offset={offset:<6} rows={n:<5} count={res.get('count')} state={data.get('state')}")
    if n == 0:
        break
    offset += n
    urec += n
    time.sleep(0.3)
save('result_pages.json', chunks)

print("== positionInfo / transactionInfo / log")
def page_by_date(ep, key):
    """positionInfo/transactionInfo page by dateOffset (50 dates per page)."""
    rows, seen, date_off, pages = [], set(), '', 0
    while pages < 200:
        d = (get(ep, {'backtestId': BT, 'offset': 0, 'dateOffset': date_off}).get('data') or {})
        batch = d.get(key) or []
        if not batch:
            break
        added = 0
        for r in batch:
            h = json.dumps(r, sort_keys=True, ensure_ascii=False)
            if h not in seen:
                seen.add(h); rows.append(r); added += 1
        last = max(r['date'] for r in batch)
        pages += 1
        print(f"  {key:<12} page{pages}: from {date_off or 'start':<10} rows={len(batch):<4} new={added:<4} through {last}")
        if last == date_off or added == 0:
            break
        date_off = last
    return rows

pos = get('/algorithm/backtest/positionInfo', {'backtestId': BT, 'offset':0, 'dateOffset':''})
pos_rows = page_by_date('/algorithm/backtest/positionInfo', 'position')
save('positionInfo.json', {'data': {'position': pos_rows, 'max': False, 'status': 2}})
print(f"  => positions {len(pos_rows)} rows over {len({r['date'] for r in pos_rows})} dates")

tr_rows = page_by_date('/algorithm/backtest/transactionInfo', 'transaction')
save('transactionInfo.json', {'data': {'transaction': tr_rows, 'max': False, 'status': 2}})
print(f"  => transactions {len(tr_rows)} rows over {len({r['date'] for r in tr_rows})} dates")

logs, loff = [], 0
while True:
    lg = get('/algorithm/backtest/log', {'backtestId': BT, 'offset': loff})
    d = lg.get('data') or {}
    arr = d.get('logArr') or []
    logs.extend(arr)
    print(f"  log offset={loff:<4} got={len(arr):<4} max={d.get('max')}")
    if not arr or d.get('max') or len(arr) == 0:
        break
    loff += len(arr)
    time.sleep(0.2)
save('log_pages.json', logs)
print(f"  log total       -> raw/log_pages.json  {len(logs)} lines")

meta = {
    'backtestId': BT, 'sourceUrl': f"{BASE}/algorithm/backtest/detail?backtestId={BT}",
    'collectedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
    'runTime': {k: d.get(k) for k in ('startTime','endTime','addTime','runStartTime','needSeconds','status')},
}
json.dump(meta, open(os.path.join(RAW,'meta.json'),'w'), ensure_ascii=False, indent=1)
print("done")
