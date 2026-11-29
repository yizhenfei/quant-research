#!/usr/bin/env python3
import json, re, os
import pandas as pd

BT = "f2f1bf022882069d8dc38320f5f56638"
D = f"data/{BT}"; RAW = f"{D}/raw"
st = json.load(open(f"{RAW}/stats.json", encoding="utf-8"))["data"]
meta = json.load(open(f"{RAW}/meta.json", encoding="utf-8"))
risk = json.load(open(f"{RAW}/risk.json", encoding="utf-8"))["data"]["risk"]

# --- clean positions: strip HTML, extract ticker, numeric weight
p = pd.read_csv(f"{D}/positions.csv")
p["stock"] = p["stock"].str.replace(r"<[^>]+>", "", regex=True)
p["ticker"] = p["stock"].str.extract(r"\(([0-9A-Z]+\.[A-Z]+)\)")[0].fillna("CASH")
p["name"] = p["stock"].str.replace(r"\s*\([^)]*\)", "", regex=True)
p["weight_pct"] = pd.to_numeric(p["positionPersent"].astype(str).str.rstrip("%"), errors="coerce")
p = p[["date","time","ticker","name","stock","security","side","amount","price","value","avgCost","gain",
       "dailyGains","gainPercent","weight_pct","positionPersent","totalValue","truePrice","trueAvgCost","trueAmount","trueGainPercent"]]
p.to_csv(f"{D}/positions.csv", index=False, encoding="utf-8-sig")

d = pd.read_csv(f"{D}/daily.csv")
t = pd.read_csv(f"{D}/transactions.csv")
monthly = pd.DataFrame(risk["algorithmPeriodReturn"])
monthly.to_csv(f"{D}/monthly_returns.csv", index=False, encoding="utf-8-sig")

def pct(x, n=2): return f"{x*100:.{n}f}%"
rows = [
    "# 聚宽回测数据快照 — 达利欧原版全天候策略_A股本土版", "",
    f"- 回测 ID：`{BT}`",
    f"- 页面：<https://www.joinquant.com/algorithm/backtest/detail?backtestId={BT}>",
    f"- 采集时间：{meta['collectedAt']}",
    f"- 区间：{meta['runTime']['startTime'][:10]} → {meta['runTime']['endTime'][:10]}（{st['trading_days']} 个交易日）",
    f"- 初始资金：￥1,000,000　频率：日线　耗时：{meta['runTime']['needSeconds']} 秒",
    f"- 基准：沪深300", "",
    "## 核心指标", "",
    "| 指标 | 数值 | 指标 | 数值 |", "|---|---|---|---|",
    f"| 策略收益 | {pct(st['algorithm_return'])} | 基准收益 | {pct(st['benchmark_return'])} |",
    f"| 年化收益 | {pct(st['annual_algo_return'])} | 超额收益 | {pct(st['excess_return'])} |",
    f"| 阿尔法 | {st['alpha']:.4f} | 贝塔 | {st['beta']:.4f} |",
    f"| 夏普比率 | {st['sharpe']:.3f} | 索提诺比率 | {st['sortino']:.3f} |",
    f"| 信息比率 | {st['information']:.3f} | 策略波动率 | {pct(st['algorithm_volatility'])} |",
    f"| 基准波动率 | {pct(st['benchmark_volatility'])} | 最大回撤 | {pct(st['max_drawdown'])} |",
    f"| 最大回撤区间 | {' → '.join(st['max_drawdown_period'])} | 超额最大回撤 | {st['excess_return_max_drawdown']} |",
    f"| 胜率 | {pct(st['win_ratio'])} | 盈亏比 | {st['profit_loss_ratio']:.2f} |",
    f"| 盈利次数 | {st['win_count']} | 亏损次数 | {st['lose_count']} |",
    f"| 日胜率 | {pct(st['day_win_ratio'])} | 换手率 | {st['turnover_rate']:.6f} |", "",
    "## 交易与持仓", "",
    f"- 成交记录 {len(t)} 条，分布在 {t.date.nunique()} 个交易日（买 {(t.transaction=='买').sum()} / 卖 {(t.transaction=='卖').sum()}），手续费合计 ￥{t.commission.sum():,.2f}",
    f"- 每日持仓 {len(p)} 行，覆盖 {p.date.nunique()} 个交易日、{p.ticker.nunique()} 个标的（含现金）",
    "- 日志 84 条，含 1 条 2026-11-02 的下单失败告警（黄金ETF 资金不足、数量被调整）", "",
    "### 平均权重", "",
    "| 标的 | 平均权重 |", "|---|---|",
]
aw = p[p.ticker != "CASH"].groupby(["ticker","name"]).weight_pct.mean().sort_values(ascending=False)
for (tk, nm), v in aw.items():
    rows.append(f"| {nm} ({tk}) | {v:.2f}% |")
rows += ["", "## 文件清单", "",
    "| 文件 | 内容 |", "|---|---|",
    "| `strategy.py` | 策略源码（296 行） |",
    "| `daily.csv` | 1673 个交易日的策略/基准累计收益、超额、每日盈亏、买卖金额、四大类资产权重 |",
    "| `positions.csv` | 每日持仓明细（13368 行，21 列） |",
    "| `transactions.csv` | 逐笔成交（112 行，19 列，含手续费/成交价/状态） |",
    "| `logs.txt` | 运行日志（84 行） |",
    "| `stats.csv` / `stats.json` | 33 项绩效指标 |",
    "| `monthly_returns.csv` | 月度收益（1/3/6/12 个月，83 个月） |",
    "| `raw/` | 所有原始 API JSON 响应 |",
]
open(f"{D}/README.md", "w", encoding="utf-8").write("\n".join(rows))

# single JSON bundle
bundle = {"meta": meta, "stats": st,
          "daily": d.to_dict("records"),
          "transactions": t.to_dict("records"),
          "positions": p.to_dict("records"),
          "logs": open(f"{D}/logs.txt", encoding="utf-8").read().splitlines(),
          "monthly": risk["algorithmPeriodReturn"]}
json.dump(bundle, open(f"{D}/backtest_bundle.json", "w", encoding="utf-8"), ensure_ascii=False)
print(open(f"{D}/README.md", encoding="utf-8").read()[:1200])
