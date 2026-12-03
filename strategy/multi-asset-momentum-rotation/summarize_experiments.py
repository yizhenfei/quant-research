"""统计聚宽导出的成交、年换手、日均仓位及持仓表损益。直接运行可复算五组实验。"""

import ast
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXPERIMENTS = [
    ROOT / 'backtest_v1',
    *(ROOT / 'experiments' / name for name in (
        'v2_var1_raw_weekly', 'v2_var2_raw_daily_set',
        'v2_var3_sharpe_weekly', 'v2_var4_sharpe_daily_set')),
]


def asset_groups(version):
    path = ROOT / f'multi_asset_momentum_{version}_jq.py'
    labels = {'OFFENSIVE_ETFS': '进攻', 'DEFENSIVE_ETFS': '防御', 'CASH_ETF': '货币ETF'}
    groups = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in labels:
                value = ast.literal_eval(node.value)
                for code in (value,) if isinstance(value, str) else value:
                    groups[code] = labels[name]
    return groups


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        yield from csv.DictReader(f)


def summarize(path, groups):
    dates = [r['date'] for r in rows(path / 'daily_returns.csv')]
    holdings = defaultdict(Counter)
    pnl = dict.fromkeys(groups, 0.0)
    for r in rows(path / 'daily_positions.csv'):
        if 'label-cash' in r['security_name']:
            group = '账户现金'
        else:
            code = re.search(r'\d{6}\.(?:XSHE|XSHG)', r['security_name']).group()
            group = groups[code]
            pnl[code] += float(r['daily_pnl'])
        holdings[r['date']][group] += float(r['market_value'])
    if set(dates) != set(holdings):
        raise ValueError(f'{path.name} 持仓日期与净值日期不一致')

    gross = Counter()
    count = 0
    for r in rows(path / 'transactions.csv'):
        date = r['datetime'][:10]
        if date not in holdings:
            raise ValueError(f'成交日期缺少对应持仓记录 {date}')
        gross[date] += abs(float(r['value']))
        count += 1

    weights = Counter()
    turnover = Counter()
    for date in dates:
        assets = holdings[date]
        equity = sum(assets.values())
        for group, value in assets.items():
            weights[group] += value / equity / len(dates)
        turnover[date[:4]] += gross[date] / (2 * equity)
    audit = json.loads((path / 'summary_metrics.json').read_text())['log_audit']
    return {
        '成交笔数': count, '单边年化换手_倍': sum(turnover.values()) * 250 / len(dates),
        '各年单边换手_倍': dict(turnover), '日均仓位': dict(weights),
        '累计daily_pnl_元': {k: round(v, 2) for k, v in pnl.items()},
        'ERROR': audit['error_count'], 'WARN': audit['warn_count'],
    }


if __name__ == '__main__':
    results = {p.name: summarize(p, asset_groups('v1' if p.name == 'backtest_v1' else 'v2'))
               for p in EXPERIMENTS}
    print(json.dumps(results, ensure_ascii=False, indent=2))
