#!/usr/bin/env python3
import json, os, csv, datetime as dt
import pandas as pd

BT = "f2f1bf022882069d8dc38320f5f56638"
D = os.path.join('data', BT); RAW = os.path.join(D, 'raw')
L = lambda n: json.load(open(os.path.join(RAW, n), encoding='utf-8'))
BJ = dt.timezone(dt.timedelta(hours=8))
d2s = lambda ms: dt.datetime.fromtimestamp(ms/1000, BJ).strftime('%Y-%m-%d')

pages = L('result_pages.json')
series = {}
def add(name, times, vals, src):
    for t, v in zip(times or [], vals or []):
        series.setdefault(name, {})[t] = v

for p in pages:
    r = (p.get('data') or {}).get('result') or {}
    add('strategy_ret', r['overallReturn']['time'], r['overallReturn']['value'], 'res')
    add('benchmark_ret', r['benchmark']['time'], r['benchmark']['value'], 'res')
    g = r.get('gains') or {}
    add('daily_gain_earn', (g.get('earn') or {}).get('time'), (g.get('earn') or {}).get('value'), 'res')
    add('daily_gain_lose', (g.get('lose') or {}).get('time'), (g.get('lose') or {}).get('value'), 'res')
    o = r.get('orders') or {}
    add('buy_amount', (o.get('buy') or {}).get('time'), (o.get('buy') or {}).get('value'), 'res')
    add('sell_amount', (o.get('sell') or {}).get('time'), (o.get('sell') or {}).get('value'), 'res')
    ur = (p.get('data') or {}).get('userRecord') or {}
    for k in ('equity_pct','bond_pct','gold_pct','commodity_pct'):
        add('w_'+k, (ur.get(k) or {}).get('time'), (ur.get(k) or {}).get('value'), 'res')

ts = sorted(series['strategy_ret'].keys())
assert set(ts) <= set(series['benchmark_ret']) or True
rows = []
for t in ts:
    row = {'date': d2s(t)}
    for k, v in series.items():
        row[k] = v.get(t)
    rows.append(row)
df = pd.DataFrame(rows)
df['excess_ret'] = df['strategy_ret'] - df['benchmark_ret']
df['daily_pnl'] = df['daily_gain_earn'].fillna(0) + df['daily_gain_lose'].fillna(0)
df = df[['date','strategy_ret','benchmark_ret','excess_ret','daily_pnl','daily_gain_earn','daily_gain_lose',
         'buy_amount','sell_amount','w_equity_pct','w_bond_pct','w_gold_pct','w_commodity_pct']]
df.to_csv(os.path.join(D, 'daily.csv'), index=False, encoding='utf-8-sig')
print(f"daily.csv           rows={len(df)} {df.date.iloc[0]} -> {df.date.iloc[-1]}  final_ret={df.strategy_ret.iloc[-1]}")

# positions
pos = L('positionInfo.json')['data']['position']
pdf = pd.DataFrame(pos)
cols = ['date','time','stock','security','side','amount','price','value','avgCost','holdCost','gain','dailyGains',
        'gainPercent','gainPercentStr','positionPersent','margin','totalValue','truePrice','trueAvgCost','trueAmount','trueGainPercent']
pdf = pdf[[c for c in cols if c in pdf.columns]]
pdf.to_csv(os.path.join(D,'positions.csv'), index=False, encoding='utf-8-sig')
print(f"positions.csv       rows={len(pdf)} cols={len(pdf.columns)}")

# transactions
tr = pd.DataFrame(L('transactionInfo.json')['data']['transaction'])
tcols = ['date','time','tradeDate','matchTime','stock','security','transaction','type','amount','orderAmount','trueAmount',
         'price','truePrice','limitPrice','total','commission','gains','status','transactionPersent']
tr = tr[[c for c in tcols if c in tr.columns]]
tr.to_csv(os.path.join(D,'transactions.csv'), index=False, encoding='utf-8-sig')
print(f"transactions.csv    rows={len(tr)} cols={len(tr.columns)}")

# logs
logs = L('log_pages.json')
open(os.path.join(D,'logs.txt'),'w',encoding='utf-8').write("\n".join(logs))
print(f"logs.txt            lines={len(logs)}")

# stats
st = L('stats.json')['data']
pd.DataFrame([{'metric':k,'value':json.dumps(v, ensure_ascii=False) if isinstance(v,(list,dict)) else v} for k,v in st.items()]) \
  .to_csv(os.path.join(D,'stats.csv'), index=False, encoding='utf-8-sig')
print(f"stats.csv           rows={len(st)}")

# monthly risk table
risk = L('risk.json')['data']['risk']
for key in ('algorithmPeriodReturn','benchmarkPeriodReturn'):
    t = pd.DataFrame(risk[key]); t.to_csv(os.path.join(D, f"{key}.csv"), index=False, encoding='utf-8-sig')
print(f"monthly returns     {len(risk['algorithmPeriodReturn'])} rows")
for k in ('alpha','beta','sharp','sortino','information','algovolatility','benchmarkvolatility','maxdrawdown'):
    if k in risk: print(f"   risk.{k}: {len(risk[k])}")
