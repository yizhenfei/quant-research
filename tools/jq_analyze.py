#!/usr/bin/env python3
"""
Standardized local JoinQuant backtest attribution & Markdown report generator.
Zero external dependencies (Python standard library only).

Usage:
    python3 tools/jq_analyze.py <backtest_dir> [backtest_dir2 ...] [--rf 0.02]
"""
import csv
import json
import math
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def parse_float(val, default=None):
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def calc_max_dd(navs, dates):
    peak = -1.0
    peak_date = dates[0] if dates else ""
    max_dd = 0.0
    dd_start = dd_end = ""
    for nav, d in zip(navs, dates):
        if nav > peak:
            peak = nav
            peak_date = d
        dd = (nav / peak) - 1.0 if peak > 0 else 0.0
        if dd < max_dd:
            max_dd = dd
            dd_start = peak_date
            dd_end = d
    return max_dd, dd_start, dd_end


def calc_series_stats(navs, dates, rf=0.02):
    if len(navs) < 2:
        return {}
    daily_rets = [(navs[i] / navs[i - 1]) - 1.0 for i in range(1, len(navs)) if navs[i - 1] > 0]
    n = len(daily_rets)
    if n == 0:
        return {}
    cum_ret = (navs[-1] / navs[0]) - 1.0

    # Trading-day CAGR (250 trading days/year, matches JoinQuant convention)
    years = n / 250.0
    ann_ret = (1.0 + cum_ret) ** (1.0 / years) - 1.0 if years > 0 else 0.0

    mean_r = sum(daily_rets) / n
    var_r = sum((r - mean_r) ** 2 for r in daily_rets) / max(n - 1, 1)
    ann_vol = math.sqrt(var_r * 250.0)

    sharpe_rf = (ann_ret - rf) / ann_vol if ann_vol > 0 else 0.0
    sharpe_jq = (ann_ret - 0.04) / ann_vol if ann_vol > 0 else 0.0

    rf_daily = rf / 250.0
    downside = [min(0.0, r - rf_daily) ** 2 for r in daily_rets]
    down_vol = math.sqrt((sum(downside) / max(n, 1)) * 250.0)
    sortino = (ann_ret - rf) / down_vol if down_vol > 0 else 0.0

    max_dd, dd_start, dd_end = calc_max_dd(navs, dates)
    calmar = ann_ret / abs(max_dd) if max_dd < 0 else 0.0

    return {
        "days": n,
        "cum_ret": cum_ret,
        "ann_ret": ann_ret,
        "ann_vol": ann_vol,
        "max_dd": max_dd,
        "dd_start": dd_start,
        "dd_end": dd_end,
        "sharpe_rf": sharpe_rf,
        "sharpe_jq": sharpe_jq,
        "sortino": sortino,
        "calmar": calmar,
    }


def analyze_dir(bt_dir: Path, rf=0.02):
    dr_path = bt_dir / "daily_returns.csv"
    if not dr_path.exists():
        raise FileNotFoundError(f"daily_returns.csv not found in {bt_dir}")

    dates, navs, bm_navs = [], [], []
    with dr_path.open("r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            d = (row.get("date") or row.get("datetime") or "")[:10]
            if not d:
                continue
            nav = parse_float(row.get("nav"))
            if nav is None:
                ret_pct = parse_float(row.get("strategy_cumulative_return_pct"))
                if ret_pct is not None:
                    nav = 1.0 + ret_pct / 100.0
            if nav is None:
                continue
            bm_pct = parse_float(row.get("benchmark_cumulative_return_pct"), 0.0)
            dates.append(d)
            navs.append(nav)
            bm_navs.append(1.0 + bm_pct / 100.0)

    # Prepend initial baseline (1.0) so first-day return is included
    full_navs = [1.0] + navs
    full_dates = [dates[0]] + dates
    overall = calc_series_stats(full_navs, full_dates, rf=rf)

    # Load summary_metrics.json if available for official JQ metrics
    summary_path = bt_dir / "summary_metrics.json"
    jq_meta = {}
    if summary_path.exists():
        jq_meta = json.loads(summary_path.read_text(encoding="utf-8"))

    # Yearly breakdown
    by_year = defaultdict(list)
    for i, d in enumerate(dates):
        by_year[d[:4]].append(i)

    yearly = []
    prev_nav = 1.0
    prev_bm = 1.0
    win_years = 0
    for yr in sorted(by_year.keys()):
        idxs = by_year[yr]
        yr_dates = [dates[i] for i in idxs]
        yr_navs = [prev_nav] + [navs[i] for i in idxs]
        yr_bm_end = bm_navs[idxs[-1]]
        yr_ret = (yr_navs[-1] / prev_nav) - 1.0
        bm_ret = (yr_bm_end / prev_bm) - 1.0 if prev_bm > 0 else 0.0
        if yr_ret > 0:
            win_years += 1
        st = calc_series_stats(yr_navs, [yr_dates[0]] + yr_dates, rf=rf)
        yearly.append({
            "year": yr,
            "ret": yr_ret,
            "bm_ret": bm_ret,
            "excess": yr_ret - bm_ret,
            "ann_vol": st.get("ann_vol", 0.0),
            "max_dd": st.get("max_dd", 0.0),
            "sharpe_rf": st.get("sharpe_rf", 0.0),
        })
        prev_nav = yr_navs[-1]
        prev_bm = yr_bm_end

    # Log audit
    log_path = bt_dir / "backtest_logs.txt"
    errors, warns = [], []
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if re.search(r"\bERROR\b", line):
                errors.append(line)
            elif re.search(r"\bWARN(?:ING)?\b", line):
                warns.append(line)

    jq_m = jq_meta.get("metrics") or {}
    return {
        "name": bt_dir.name,
        "strategy": jq_meta.get("strategy") or bt_dir.name,
        "period": f"{dates[0]} ~ {dates[-1]}",
        "overall": overall,
        "jq_sharpe": parse_float(jq_m.get("sharpe")),
        "jq_ann_ret": parse_float(jq_m.get("annual_algo_return")),
        "jq_cum_ret": parse_float(jq_m.get("algorithm_return")),
        "jq_vol": parse_float(jq_m.get("algorithm_volatility")),
        "jq_mdd": parse_float(jq_m.get("max_drawdown")),
        "jq_sortino": parse_float(jq_m.get("sortino")),
        "win_years": win_years,
        "total_years": len(yearly),
        "yearly": yearly,
        "errors": errors,
        "warns": warns,
    }


def pct(x):
    return f"{x * 100:+.2f}%" if x is not None else "--"


def pct_plain(x):
    return f"{x * 100:.2f}%" if x is not None else "--"


def print_single_report(res, rf):
    o = res["overall"]
    jq_sh = f"{res['jq_sharpe']:.3f}" if res["jq_sharpe"] is not None else f"{o['sharpe_jq']:.3f}"
    print(f"### 回测归因报告：{res['name']} (`{res['period']}`，共 {o['days']} 交易日)\n")
    print("| 累计收益 | 年化收益 | 年化波动 | 最大回撤 (区间) | 夏普 (rf={:.0f}%) | 聚宽夏普 (rf=4%) | 索提诺 | 卡玛 | 年度胜率 | 日志告警 |".format(rf * 100))
    print("|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    mdd_str = f"{pct(o['max_dd'])} ({o['dd_start']}~{o['dd_end']})"
    print(
        f"| {pct(o['cum_ret'])} | {pct(o['ann_ret'])} | {pct_plain(o['ann_vol'])} | {mdd_str} "
        f"| {o['sharpe_rf']:.2f} | {jq_sh} | {o['sortino']:.2f} | {o['calmar']:.2f} "
        f"| {res['win_years']}/{res['total_years']} | E:{len(res['errors'])} W:{len(res['warns'])} |\n"
    )

    print("| 年份 | 策略收益 | 基准收益 | 超额收益 | 年化波动 | 年内最大回撤 | 夏普 (rf={:.0f}%) |".format(rf * 100))
    print("|:---:|---:|---:|---:|---:|---:|---:|")
    for y in res["yearly"]:
        print(
            f"| {y['year']} | {pct(y['ret'])} | {pct(y['bm_ret'])} | {pct(y['excess'])} "
            f"| {pct_plain(y['ann_vol'])} | {pct(y['max_dd'])} | {y['sharpe_rf']:.2f} |"
        )

    if res["errors"] or res["warns"]:
        print(f"\n> 日志审计：`ERROR` {len(res['errors'])} 条，`WARN` {len(res['warns'])} 条")
        for line in (res["errors"] + res["warns"])[:5]:
            print(f"> - `{line[:160]}`")


def print_comparison(results, rf):
    print(f"### 多版本回测横向对比 (rf={rf * 100:.0f}%)\n")
    print("| 目录 | 区间 | 累计收益 | 年化收益 | 年化波动 | 最大回撤 | 夏普 (rf={:.0f}%) | 聚宽夏普 | 卡玛 | 年度胜率 | 日志告警 |".format(rf * 100))
    print("|:---|:---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in results:
        o = r["overall"]
        jq_sh = f"{r['jq_sharpe']:.3f}" if r["jq_sharpe"] is not None else f"{o['sharpe_jq']:.3f}"
        print(
            f"| `{r['name']}` | {r['period']} | {pct(o['cum_ret'])} | {pct(o['ann_ret'])} "
            f"| {pct_plain(o['ann_vol'])} | {pct(o['max_dd'])} | {o['sharpe_rf']:.2f} | {jq_sh} "
            f"| {o['calmar']:.2f} | {r['win_years']}/{r['total_years']} | E:{len(r['errors'])} W:{len(r['warns'])} |"
        )


def main():
    args = sys.argv[1:]
    rf = 0.02
    dirs = []
    i = 0
    while i < len(args):
        if args[i] == "--rf" and i + 1 < len(args):
            rf = float(args[i + 1])
            i += 2
        else:
            dirs.append(Path(args[i]))
            i += 1

    if not dirs:
        print("Usage: python3 tools/jq_analyze.py <backtest_dir> [backtest_dir2 ...] [--rf 0.02]", file=sys.stderr)
        sys.exit(2)

    results = [analyze_dir(d, rf=rf) for d in dirs]
    if len(results) == 1:
        print_single_report(results[0], rf)
    else:
        print_comparison(results, rf)


if __name__ == "__main__":
    main()
