#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取并解析中证1000 20日行业市值中性化反转五分组（G1~G5）聚宽回测数据（纯标准库实现，支持本地缓存复用）。"""

import csv
import datetime as dt
import json
import math
import os
import re
import shutil
import statistics
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://www.joinquant.com"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BJ = dt.timezone(dt.timedelta(hours=8))
OUT_DIR = "/Volumes/TI600/projects/quant-research/strategy/csi1000-rev20-baseline/backtest_data"


def load_cookie():
    if os.path.exists("/tmp/jq_cookie.txt"):
        c = open("/tmp/jq_cookie.txt", encoding="utf-8").read().strip()
        if c and "=" in c:
            return c
    st_path = "/Users/zuoyiwei/.antigravity-chrome-profile/storage-state.json"
    if os.path.exists(st_path):
        st = json.load(open(st_path, encoding="utf-8"))
        pairs = [
            f"{ck['name']}={ck['value']}"
            for ck in st.get("cookies", [])
            if "joinquant.com" in ck.get("domain", "")
        ]
        if pairs:
            return "; ".join(pairs)
    raise RuntimeError("未找到可用的 JoinQuant Cookie")


def jq_get(cookie, bt_id, path, params=None):
    q = ""
    if params:
        q = "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in params.items())
    req = urllib.request.Request(
        BASE + path + q,
        headers={
            "Cookie": cookie,
            "User-Agent": UA,
            "Referer": f"{BASE}/algorithm/backtest/detail?backtestId={bt_id}",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def collect_one_group(cookie, group_name, bt_id):
    gdir = os.path.join(OUT_DIR, group_name)
    os.makedirs(gdir, exist_ok=True)
    meta_path = os.path.join(gdir, "raw_meta.json")
    logs_path = os.path.join(gdir, "logs.txt")
    daily_csv_path = os.path.join(gdir, "daily.csv")

    if os.path.exists(meta_path):
        meta_obj = json.load(open(meta_path, encoding="utf-8"))
        stats = meta_obj.get("stats") or {}
        err = meta_obj.get("errors") or []
    else:
        stats = (jq_get(cookie, bt_id, "/algorithm/backtest/stats", {"backtestId": bt_id}).get("data") or {})
        risk = ((jq_get(cookie, bt_id, "/algorithm/backtest/risk", {"backtestId": bt_id}).get("data") or {}).get("risk") or {})
        err = ((jq_get(cookie, bt_id, "/algorithm/backtest/error", {"backtestId": bt_id}).get("data") or {}).get("logArr") or [])
        rt = (jq_get(cookie, bt_id, "/algorithm/backtest/runTimeInfo", {"backtestId": bt_id, "ajax": 1}).get("data") or {})
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"stats": stats, "risk": risk, "errors": err, "runTime": rt}, f, ensure_ascii=False, indent=2)

    if os.path.exists(logs_path):
        logs = open(logs_path, encoding="utf-8").read().splitlines()
    else:
        logs, loff = [], 0
        while True:
            lg = (jq_get(cookie, bt_id, "/algorithm/backtest/log", {"backtestId": bt_id, "offset": loff}).get("data") or {})
            arr = lg.get("logArr") or []
            logs.extend(arr)
            if not arr or lg.get("max"):
                break
            loff += len(arr)
            time.sleep(0.12)
        with open(logs_path, "w", encoding="utf-8") as f:
            f.write("\n".join(logs))

    # Reuse raw cum_ret_pct / bm_cum_ret_pct / buy_cash / sell_cash if daily.csv exists, else fetch from API
    raw_series = []
    if os.path.exists(daily_csv_path):
        with open(daily_csv_path, encoding="utf-8") as f:
            reader = list(csv.DictReader(f))
        if reader and "cum_ret_pct" in reader[0]:
            for r in reader:
                raw_series.append((r["date"], float(r["cum_ret_pct"]), float(r["bm_cum_ret_pct"]), float(r["buy_cash"]), float(r["sell_cash"])))
        elif reader and "cum_ret" in reader[0]:
            # Earlier run stored percentage points directly in cum_ret / bm_cum_ret
            for r in reader:
                raw_series.append((r["date"], float(r["cum_ret"]), float(r["bm_cum_ret"]), float(r["buy_cash"]), float(r["sell_cash"])))

    if not raw_series:
        offset = urec = 0
        ret_map, bm_map, buy_map, sell_map = {}, {}, {}, {}
        while True:
            r = jq_get(cookie, bt_id, "/algorithm/backtest/result", {"backtestId": bt_id, "offset": offset, "userRecordOffset": urec})
            res = ((r.get("data") or {}).get("result") or {})
            ov = res.get("overallReturn") or {}
            times = ov.get("time") or []
            vals = ov.get("value") or []
            if not times:
                break
            for t, v in zip(times, vals):
                ret_map[t] = float(v)
            bm = res.get("benchmark") or {}
            for t, v in zip(bm.get("time") or [], bm.get("value") or []):
                bm_map[t] = float(v)
            orders = res.get("orders") or {}
            for t, v in zip((orders.get("buy") or {}).get("time") or [], (orders.get("buy") or {}).get("value") or []):
                buy_map[t] = float(v or 0.0)
            for t, v in zip((orders.get("sell") or {}).get("time") or [], (orders.get("sell") or {}).get("value") or []):
                sell_map[t] = abs(float(v or 0.0))
            offset += len(times)
            urec += len(times)
            time.sleep(0.12)
        for t in sorted(ret_map.keys()):
            d_str = dt.datetime.fromtimestamp(t / 1000.0, BJ).strftime("%Y-%m-%d")
            raw_series.append((d_str, ret_map[t], bm_map.get(t, 0.0), buy_map.get(t, 0.0), sell_map.get(t, 0.0)))

    daily_rows = []
    prev_nav = 1.0
    prev_bm_nav = 1.0
    init_cap = 10000000.0
    total_realized_one_way = 0.0

    for d_str, cum_pct, bm_pct, buy_c, sell_c in raw_series:
        # JoinQuant overallReturn.value & benchmark.value are in percentage points (e.g. 60.37 => +60.37%)
        nav = 1.0 + cum_pct / 100.0
        bm_nav = 1.0 + bm_pct / 100.0
        d_ret = nav / prev_nav - 1.0
        bm_d_ret = bm_nav / prev_bm_nav - 1.0
        prev_nav = nav
        prev_bm_nav = bm_nav
        port_val = max(1.0, nav * init_cap)
        total_realized_one_way += 0.5 * (buy_c + sell_c) / port_val
        daily_rows.append({
            "date": d_str,
            "cum_ret_pct": cum_pct,
            "bm_cum_ret_pct": bm_pct,
            "nav": round(nav, 8),
            "bm_nav": round(bm_nav, 8),
            "daily_ret": d_ret,
            "bm_daily_ret": bm_d_ret,
            "buy_cash": buy_c,
            "sell_cash": sell_c,
        })

    with open(daily_csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(daily_rows[0].keys()))
        writer.writeheader()
        writer.writerows(daily_rows)

    rebal_re = re.compile(
        r"REBAL date=(\S+) group=G(\d+) valid=(\d+) hold=(\d+) to=(\S+) avg_to=([\d.\-]+)% ic=(\S+) avg_ic=([\d.\-]+)%"
    )
    turnovers, ics, valid_counts, hold_counts = [], [], [], []
    warnings = 0
    limit_cancels = 0
    for line in logs:
        if "WARN" in line:
            warnings += 1
        if "废单" in line or "跌停" in line or "涨停" in line or "撤单" in line:
            limit_cancels += 1
        m = rebal_re.search(line)
        if m:
            valid_counts.append(int(m.group(3)))
            hold_counts.append(int(m.group(4)))
            to_s = m.group(5)
            ic_s = m.group(7)
            if to_s != "INIT" and to_s.endswith("%"):
                turnovers.append(float(to_s[:-1]) / 100.0)
            if ic_s != "NA" and ic_s.endswith("%"):
                ics.append(float(ic_s[:-1]) / 100.0)

    first_day_to = 0.5 * (daily_rows[0]["buy_cash"] + daily_rows[0]["sell_cash"]) / max(1.0, daily_rows[0]["nav"] * init_cap)
    ongoing_realized_one_way = max(0.0, total_realized_one_way - first_day_to)
    years = len(daily_rows) / 243.0 if daily_rows else 1.0
    scheduled_rebalances = (len(daily_rows) + 4) // 5  # Every 5 trading days starting day 0 => 384 rebalances over 1917 days
    ongoing_rebalances = max(1, scheduled_rebalances - 1)
    mean_target_weekly_to = statistics.mean(turnovers) if turnovers else 0.0

    ic_mean = statistics.mean(ics) if ics else None
    ic_std = statistics.stdev(ics) if len(ics) > 1 else None
    icir_weekly = (ic_mean / ic_std) if (ic_mean is not None and ic_std and ic_std > 0) else None
    icir_annual = (icir_weekly * math.sqrt(243.0 / 5.0)) if icir_weekly is not None else None

    return {
        "group": group_name,
        "backtest_id": bt_id,
        "url": f"{BASE}/algorithm/backtest/detail?backtestId={bt_id}",
        "stats": stats,
        "daily_rows": daily_rows,
        "scheduled_rebalances": scheduled_rebalances,
        "log_sampled_rebalances": len(valid_counts),
        "avg_valid_stocks": statistics.mean(valid_counts) if valid_counts else 0.0,
        "avg_hold_stocks": statistics.mean(hold_counts) if hold_counts else 0.0,
        "weekly_target_one_way_turnover": mean_target_weekly_to,
        "annual_target_one_way_turnover": mean_target_weekly_to * (243.0 / 5.0),
        "weekly_realized_one_way_turnover": ongoing_realized_one_way / ongoing_rebalances,
        "annual_realized_one_way_turnover": ongoing_realized_one_way / years,
        "jq_turnover_rate_field": stats.get("turnover_rate"),
        "rank_ic_mean": ic_mean,
        "rank_ic_std": ic_std,
        "rank_icir_weekly": icir_weekly,
        "rank_icir_annual": icir_annual,
        "rank_ic_pos_ratio": (sum(1 for x in ics if x > 0) / len(ics)) if ics else None,
        "log_warnings": warnings,
        "limit_cancels": limit_cancels,
        "log_errors": len(err),
    }


def compute_curve_stats(rets):
    n = len(rets)
    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rets:
        nav *= (1.0 + r)
        if nav > peak:
            peak = nav
        dd = 1.0 - nav / peak
        if dd > max_dd:
            max_dd = dd
    tot_ret = nav - 1.0
    ann_ret = nav ** (243.0 / n) - 1.0
    ann_vol = statistics.stdev(rets) * math.sqrt(243.0) if n > 1 else 0.0
    sharpe = (ann_ret - 0.02) / ann_vol if ann_vol > 0 else 0.0
    return {
        "total_return": tot_ret,
        "annual_return": ann_ret,
        "annual_volatility": ann_vol,
        "sharpe_rf2pct": sharpe,
        "max_drawdown": max_dd,
    }


def main():
    manifest_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/jq_csi1000_rev20_manifest.json"
    os.makedirs(OUT_DIR, exist_ok=True)
    if os.path.exists(manifest_path):
        shutil.copyfile(manifest_path, os.path.join(OUT_DIR, "manifest.json"))
    manifest = json.load(open(manifest_path, encoding="utf-8"))
    cookie = load_cookie()

    runs = manifest["runs"]
    results = {}
    for g in ["G1", "G2", "G3", "G4", "G5"]:
        bt_id = runs[g]
        print(f"Processing {g} ({bt_id})...")
        results[g] = collect_one_group(cookie, g, bt_id)

    dates = [r["date"] for r in results["G5"]["daily_rows"]]
    by_group_date = {
        g: {r["date"]: r for r in results[g]["daily_rows"]}
        for g in ["G1", "G2", "G3", "G4", "G5"]
    }

    combined_rows = []
    ew_nav = 1.0
    ls_nav = 1.0
    ew_rets, ls_rets, bm_rets = [], [], []
    by_year = {}

    for d in dates:
        bm_r = by_group_date["G5"][d]["bm_daily_ret"]
        bm_nav = by_group_date["G5"][d]["bm_nav"]
        g_rets = {g: by_group_date[g][d]["daily_ret"] for g in ["G1", "G2", "G3", "G4", "G5"]}
        ew_r = sum(g_rets.values()) / 5.0
        ls_r = g_rets["G5"] - g_rets["G1"]
        ew_nav *= (1.0 + ew_r)
        ls_nav *= (1.0 + ls_r)
        ew_rets.append(ew_r)
        ls_rets.append(ls_r)
        bm_rets.append(bm_r)

        yr = d[:4]
        by_year.setdefault(yr, []).append((g_rets, bm_r, ew_r, ls_r))

        combined_rows.append({
            "date": d,
            "CSI1000_nav": round(bm_nav, 6),
            "EW_nav": round(ew_nav, 6),
            "G1_nav": round(by_group_date["G1"][d]["nav"], 6),
            "G2_nav": round(by_group_date["G2"][d]["nav"], 6),
            "G3_nav": round(by_group_date["G3"][d]["nav"], 6),
            "G4_nav": round(by_group_date["G4"][d]["nav"], 6),
            "G5_nav": round(by_group_date["G5"][d]["nav"], 6),
            "LS_G5_G1_nav": round(ls_nav, 6),
        })

    with open(os.path.join(OUT_DIR, "quintile_daily_curves.csv"), "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(combined_rows[0].keys()))
        writer.writeheader()
        writer.writerows(combined_rows)

    yearly = []
    for yr in sorted(by_year.keys()):
        items = by_year[yr]
        row = {"year": yr, "days": len(items)}
        for g in ["G1", "G2", "G3", "G4", "G5"]:
            nav_y = 1.0
            for g_rets, _, _, _ in items:
                nav_y *= (1.0 + g_rets[g])
            row[g] = nav_y - 1.0
        bm_y = ew_y = ls_y = 1.0
        for _, bm_r, ew_r, ls_r in items:
            bm_y *= (1.0 + bm_r)
            ew_y *= (1.0 + ew_r)
            ls_y *= (1.0 + ls_r)
        row["CSI1000"] = bm_y - 1.0
        row["EW_Universe"] = ew_y - 1.0
        row["LS_G5_minus_G1"] = ls_y - 1.0
        row["G5_excess_vs_CSI1000"] = row["G5"] - row["CSI1000"]
        row["G5_excess_vs_EW"] = row["G5"] - row["EW_Universe"]
        row["G4_excess_vs_CSI1000"] = row["G4"] - row["CSI1000"]
        yearly.append(row)

    ew_stats = compute_curve_stats(ew_rets)
    ls_stats = compute_curve_stats(ls_rets)
    bm_stats = compute_curve_stats(bm_rets)

    # Round-trip friction cost: buy 1.5bp + sell 1.5bp + stamp duty 5bp + slippage 10bp (0.05% each side) = 18bp (0.0018) per one-way+back turn
    ROUND_TRIP_COST = 0.0018
    avg_ew_cost = statistics.mean(results[k]["annual_realized_one_way_turnover"] for k in ["G1", "G2", "G3", "G4", "G5"]) * ROUND_TRIP_COST

    summary = {
        "strategy_name": manifest.get("strategy_name"),
        "editor_url": manifest.get("editor_url"),
        "date_range": [dates[0], dates[-1]],
        "trading_days": len(dates),
        "factor_ic": {
            "rank_ic_mean": results["G5"]["rank_ic_mean"],
            "rank_ic_std": results["G5"]["rank_ic_std"],
            "rank_icir_weekly": results["G5"]["rank_icir_weekly"],
            "rank_icir_annual": results["G5"]["rank_icir_annual"],
            "rank_ic_pos_ratio": results["G5"]["rank_ic_pos_ratio"],
        },
        "long_short_G5_minus_G1_net": ls_stats,
        "equal_weight_5groups_net": ew_stats,
        "equal_weight_5groups_gross_est_annual": ew_stats["annual_return"] + avg_ew_cost,
        "csi1000_benchmark": bm_stats,
        "groups": {},
        "yearly_returns": yearly,
    }

    for g in ["G1", "G2", "G3", "G4", "G5"]:
        r = results[g]
        st = r["stats"]
        ann_net = float(st.get("annual_algo_return", 0.0))
        ann_bm = float(st.get("annual_bm_return", 0.0))
        # Multiplicative gross approximation: (1 + r_net) * (1 + cost)^turns - 1 ≈ r_net + (1 + r_net)*cost_drag
        est_cost_drag = (1.0 + ann_net) * r["annual_realized_one_way_turnover"] * ROUND_TRIP_COST
        summary["groups"][g] = {
            "backtest_id": r["backtest_id"],
            "url": r["url"],
            "total_return_net": st.get("algorithm_return"),
            "annual_return_net": ann_net,
            "annual_return_gross_est": ann_net + est_cost_drag,
            "benchmark_annual_return": ann_bm,
            "excess_annual_vs_csi1000_geom": ann_net - ann_bm,
            "excess_total_jq": st.get("excess_return"),
            "excess_annual_vs_ew_net": ann_net - ew_stats["annual_return"],
            "excess_annual_vs_ew_gross_est": (ann_net + est_cost_drag) - (ew_stats["annual_return"] + avg_ew_cost),
            "sharpe": st.get("sharpe"),
            "alpha": st.get("alpha"),
            "beta": st.get("beta"),
            "max_drawdown": st.get("max_drawdown"),
            "excess_max_drawdown": st.get("excess_return_max_drawdown"),
            "volatility": st.get("algorithm_volatility"),
            "win_ratio": st.get("win_ratio"),
            "profit_loss_ratio": st.get("profit_loss_ratio"),
            "weekly_target_one_way_turnover": r["weekly_target_one_way_turnover"],
            "weekly_realized_one_way_turnover": r["weekly_realized_one_way_turnover"],
            "annual_target_one_way_turnover": r["annual_target_one_way_turnover"],
            "annual_realized_one_way_turnover": r["annual_realized_one_way_turnover"],
            "estimated_annual_cost_drag": est_cost_drag,
            "jq_turnover_rate_field": r["jq_turnover_rate_field"],
            "scheduled_rebalances": r["scheduled_rebalances"],
            "log_sampled_rebalances": r["log_sampled_rebalances"],
            "avg_valid_stocks": r["avg_valid_stocks"],
            "avg_hold_stocks": r["avg_hold_stocks"],
            "log_warnings": r["log_warnings"],
            "limit_cancels": r["limit_cancels"],
            "log_errors": r["log_errors"],
        }

    out_json = os.path.join(OUT_DIR, "quintile_summary.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"Saved summary -> {out_json}")


if __name__ == "__main__":
    main()
