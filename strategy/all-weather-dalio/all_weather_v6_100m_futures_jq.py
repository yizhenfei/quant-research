# -*- coding: utf-8 -*-
"""
达利欧全天候策略（All Weather Portfolio）— 聚宽 v6（1亿元机构级 · 全期货化 + 银华日利现金生息 · 2倍杠杆 ERC 版）

策略概述：
    面向 1 亿元机构资金体量，在 v5（完整协方差矩阵 · 25/25/25/25 严格等风险贡献 + 2倍杠杆）基础上，
    将国内所有可期货化资产全部切换为期货主力合约，并把释放出的巨额闲置流动资金自动归集至无风险货币 ETF（银华日利 511880.XSHG）生息：
    - pindex=0 (stock)         : 标普500ETF (513500.XSHG, 因境内无美股期货) + 银华日利货币ETF (511880.XSHG, 自动归集闲置现金)
    - pindex=1 (index_futures) : 沪深300股指期货 (IF) + 中金所国债期货 (升级前 T+TF，TL满样本后升级为 TL+T)
    - pindex=2 (futures)       : 上期所沪金期货 (AU) + 商品期货篮子 (豆粕 M + 沪铜 CU + 上海原油 SC，补齐纯正国际原油敞口)

推荐聚宽回测设置：
    - 回测区间：2020-01-01 至 2026-11-27
    - 初始资金：100,000,000 元（1 亿元）
    - 回测频率：天（日线）
"""

from jqdata import *
import builtins
import math
import re
import numpy as np

_py_sum = builtins.sum


# ==============================================================================
# 策略参数配置区
# ==============================================================================

TARGET_LEVERAGE = 3.0          # 目标总名义杠杆倍数（1亿本金 -> 3亿总名义敞口）

# 三子账户初始资金分配（pindex=0: 股票+货币ETF, pindex=1: 金融期货, pindex=2: 商品期货）
INIT_STOCK_CASH_RATIO = 0.45
INIT_FIN_FUT_RATIO = 0.40
INIT_COM_FUT_RATIO = 0.15

# 期货子账户安全垫（保证金倍数与占总净值最低比例）
FIN_FUT_MIN_RATIO = 0.25       # 金融期货子账户至少保留总净值的 25%
COM_FUT_MIN_RATIO = 0.12       # 商品期货子账户至少保留总净值的 12%
FUT_MARGIN_BUFFER = 2.2        # 期货子账户权益至少为预估保证金的 2.2 倍

# 无风险现金管理工具（场内 T+0 货币 ETF：银华日利，实盘免佣金、买卖价差约 0.001~0.002 元）
MMF_ETF = '511880.XSHG'
ENABLE_MMF_SWEEP = True
MMF_CASH_RESERVE_RATIO = 0.005 # 现货账户保留 0.5% 活期现金，其余全部归集进银华日利

# 四大类目标风险预算（总和 = 1.0，对齐桥水原版四象限：股 35% / 债 35% / 通胀实物 30% [金15%+商15%]）
RISK_BUDGETS = {
    'equity': 0.35,     # 17.5% IF(沪深300期货) + 17.5% 513500(标普500ETF)
    'bond': 0.35,       # 升级前 17.5% T + 17.5% TF；升级后 17.5% TL + 17.5% T
    'gold': 0.15,       # 15.0% AU(沪金期货)
    'commodity': 0.15,  # 等分 M(豆粕) + CU(沪铜) + SC(上海原油)
}

# 各资产标的池
US_EQUITY_ETF = '513500.XSHG'
CN_EQUITY_FUT = 'IF'
BASE_BOND_FUTS = ['T', 'TF']
ENABLE_DURATION_UPGRADE = True
DURATION_UPGRADE_DATE = '2023-05-01'
UPGRADED_BOND_FUTS = ['TL', 'T']
GOLD_FUT = 'AU'
COMMODITY_FUTS = ['M', 'CU', 'SC']

# 期货交易所映射与合约乘数（聚宽代码规范）
FUTURE_EXCHANGE = {
    'IF': 'CCFX',
    'TF': 'CCFX',
    'T':  'CCFX',
    'TL': 'CCFX',
    'AU': 'XSGE',
    'CU': 'XSGE',
    'M':  'XDCE',
    'SC': 'XINE',
}

FUTURE_MULTIPLIER = {
    'IF': 300.0,
    'TF': 10000.0,
    'T':  10000.0,
    'TL': 10000.0,
    'AU': 1000.0,
    'CU': 5.0,
    'M':  10.0,
    'SC': 1000.0,
}

# 聚宽全局期货保证金率（8% 兼顾国债 3.5% 与股指/黄金/商品 10%~12% 的综合均值，确保零爆仓且资金高效）
FUTURES_MARGIN_RATE = 0.08

# 风险模型参数（严格截至前一日收盘，无未来函数）
COV_LOOKBACK_DAYS = 120
MIN_HISTORY_DAYS = 15
CORR_SHRINKAGE = 0.10

# 再平衡设置
REBALANCE_MONTHDAY = 1
MIN_TRADE_VALUE = 5000.0
MIN_WEIGHT_DIFF = 0.005

# 基准与费率
BENCHMARK_CODE = '000300.XSHG'
VERBOSE_LOG = True


# ==============================================================================
# 聚宽生命周期函数
# ==============================================================================

def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_option('futures_margin_rate', FUTURES_MARGIN_RATE)
    log.set_level('order', 'error')

    # 创建三子账户
    total_cash = context.portfolio.starting_cash
    c0 = total_cash * INIT_STOCK_CASH_RATIO
    c1 = total_cash * INIT_FIN_FUT_RATIO
    c2 = total_cash - c0 - c1
    set_subportfolios([
        SubPortfolioConfig(cash=c0, type='stock'),
        SubPortfolioConfig(cash=c1, type='index_futures'),
        SubPortfolioConfig(cash=c2, type='futures'),
    ])

    # 普通 ETF 费率与滑点（标普500ETF）
    set_order_cost(
        OrderCost(open_tax=0, close_tax=0, open_commission=0.0002, close_commission=0.0002, min_commission=5.0),
        type='fund',
    )
    set_slippage(PriceRelatedSlippage(0.001), type='fund')

    # 货币 ETF（银华日利 511880）实盘免佣金、盘口价差约 0.001~0.002 元
    set_order_cost(
        OrderCost(open_tax=0, close_tax=0, open_commission=0, close_commission=0, min_commission=0),
        type='fund',
        ref=MMF_ETF,
    )
    set_slippage(FixedSlippage(0.002), type='fund', ref=MMF_ETF)

    # 金融期货（IF / T / TF / TL）与商品期货（AU / M / CU / SC）费率与滑点
    set_order_cost(
        OrderCost(open_tax=0, close_tax=0, open_commission=0.000023, close_commission=0.000023, close_today_commission=0, min_commission=3.0),
        type='index_futures',
    )
    set_slippage(PriceRelatedSlippage(0.0005), type='index_futures')

    set_order_cost(
        OrderCost(open_tax=0, close_tax=0, open_commission=0.00005, close_commission=0.00005, close_today_commission=0, min_commission=3.0),
        type='futures',
    )
    set_slippage(PriceRelatedSlippage(0.0005), type='futures')

    g.target_leverage = TARGET_LEVERAGE
    g.enable_duration_upgrade = ENABLE_DURATION_UPGRADE
    g.duration_upgrade_date = DURATION_UPGRADE_DATE
    g.duration_upgraded = False
    g.cov_lookback_days = COV_LOOKBACK_DAYS
    g.min_history_days = MIN_HISTORY_DAYS
    g.corr_shrinkage = CORR_SHRINKAGE
    g.min_trade_value = MIN_TRADE_VALUE
    g.min_weight_diff = MIN_WEIGHT_DIFF
    g.verbose = VERBOSE_LOG
    g.initialized_positions = False

    # 每日开盘检查所有金融期货与商品期货主力合约换月并平滑移仓
    run_daily(roll_all_futures_if_needed, time='open', reference_security=BENCHMARK_CODE)

    # 每月首个交易日开盘执行全组合 ERC 再平衡与银华日利现金归集
    run_monthly(rebalance, monthday=REBALANCE_MONTHDAY, time='open', reference_security=BENCHMARK_CODE)

    # 每日收盘后记录四大类资产名义敞口占比及货币ETF生息仓位占比
    run_daily(record_asset_exposures, time='after_close', reference_security=BENCHMARK_CODE)


# ==============================================================================
# 工具函数
# ==============================================================================

def future_cont_code(symbol):
    return '%s9999.%s' % (symbol, FUTURE_EXCHANGE[symbol])


def extract_future_symbol(contract_code):
    m = re.match(r'^([A-Z]+)', contract_code)
    return m.group(1) if m else ''


def future_pindex(symbol):
    return 1 if FUTURE_EXCHANGE[symbol] == 'CCFX' else 2


def get_active_dominant_contract(symbol, current_dt, current_data):
    try:
        dom = get_dominant_future(symbol, date=current_dt.date())
    except Exception:
        return None
    if not dom:
        return None
    try:
        data = current_data[dom]
        if data.paused or data.last_price is None or math.isnan(data.last_price) or data.last_price <= 0:
            return None
    except Exception:
        return None
    return dom


def is_listed_etf(code, current_dt):
    try:
        sec_info = get_security_info(code)
    except Exception:
        return False
    if sec_info is None:
        return False
    today = current_dt.date()
    if sec_info.start_date is not None and today < sec_info.start_date:
        return False
    if sec_info.end_date is not None and today > sec_info.end_date:
        return False
    return True


def is_tradable_etf(code, current_dt, current_data):
    if not is_listed_etf(code, current_dt):
        return False
    data = current_data[code]
    if data.paused or data.last_price is None or math.isnan(data.last_price) or data.last_price <= 0:
        return False
    return True


# ==============================================================================
# 协方差估计与 Spinu (2013) 凸优化 ERC 求解器
# ==============================================================================

def fetch_return_series(codes, end_date, lookback_days):
    """拉取截至前一日的前复权日收益率序列，并对连续期货合约过滤换月异常跳空（无 RuntimeWarning）。"""
    df = get_price(
        codes,
        end_date=end_date,
        count=lookback_days + 1,
        frequency='daily',
        fields=['close'],
        fq='pre',
        panel=False,
    )
    pivot = df.pivot(index='time', columns='code', values='close').sort_index()
    ret_df = pivot.pct_change().iloc[1:]

    series_map = {}
    for code in codes:
        if code in ret_df.columns:
            arr = ret_df[code].values.astype(float)
            arr[~np.isfinite(arr)] = np.nan
            if not (code.endswith('.XSHG') or code.endswith('.XSHE')):
                sym = extract_future_symbol(code)
                limit = 0.04 if sym in ('T', 'TF', 'TL') else 0.12
                valid_idx = np.where(np.isfinite(arr))[0]
                if len(valid_idx) > 0:
                    bad = valid_idx[np.abs(arr[valid_idx]) > limit]
                    arr[bad] = np.nan
            series_map[code] = arr
        else:
            series_map[code] = np.full(lookback_days, np.nan)
    return series_map


def estimate_shrunk_covariance(codes, ret_series_map, min_obs, shrinkage):
    n = len(codes)
    vols = np.zeros(n)
    for i, c in enumerate(codes):
        r = ret_series_map[c]
        valid = r[np.isfinite(r)]
        vol = np.std(valid, ddof=1) if len(valid) >= 2 else 0.01
        vols[i] = max(float(vol), 1e-5)

    corr = np.eye(n)
    for i in range(n):
        ri = ret_series_map[codes[i]]
        for j in range(i + 1, n):
            rj = ret_series_map[codes[j]]
            mask = np.isfinite(ri) & np.isfinite(rj)
            if int(np.sum(mask)) >= min_obs:
                xi = ri[mask]
                xj = rj[mask]
                si = np.std(xi, ddof=1)
                sj = np.std(xj, ddof=1)
                if si > 1e-8 and sj > 1e-8:
                    cij = float(np.corrcoef(xi, xj)[0, 1])
                    if np.isfinite(cij):
                        cij = max(-0.95, min(0.95, cij))
                        corr[i, j] = cij
                        corr[j, i] = cij

    corr_shrunk = (1.0 - shrinkage) * corr + shrinkage * np.eye(n)
    eigvals, eigvecs = np.linalg.eigh(corr_shrunk)
    eigvals = np.maximum(eigvals, 1e-4)
    corr_psd = eigvecs @ np.diag(eigvals) @ eigvecs.T
    d_inv = 1.0 / np.sqrt(np.diag(corr_psd))
    corr_psd = corr_psd * np.outer(d_inv, d_inv)

    return corr_psd * np.outer(vols, vols)


def solve_risk_budget_weights(cov, budgets, max_iter=500, tol=1e-10):
    n = len(budgets)
    b = np.asarray(budgets, dtype=float)
    b = b / np.sum(b)

    diag_cov = np.maximum(np.diag(cov), 1e-12)
    x = b / np.sqrt(diag_cov)
    sigma_x = cov @ x

    for _ in range(max_iter):
        max_rel_change = 0.0
        for i in range(n):
            aii = diag_cov[i]
            ci = sigma_x[i] - aii * x[i]
            disc = ci * ci + 4.0 * aii * b[i]
            x_new = (-ci + math.sqrt(disc)) / (2.0 * aii)
            delta = x_new - x[i]
            if abs(delta) > 0.0:
                rel = abs(delta) / max(x[i], 1e-12)
                if rel > max_rel_change:
                    max_rel_change = rel
                x[i] = x_new
                sigma_x = sigma_x + cov[:, i] * delta
        if max_rel_change < tol:
            break

    return x / np.sum(x)


# ==============================================================================
# 期货每日换月移仓（覆盖金融期货 pindex=1 与商品期货 pindex=2）
# ==============================================================================

def roll_all_futures_if_needed(context):
    current_data = get_current_data()
    for pindex in (1, 2):
        fut_positions = context.subportfolios[pindex].long_positions
        if not fut_positions:
            continue
        for held_code in list(fut_positions.keys()):
            lots = fut_positions[held_code].total_amount
            if lots <= 0:
                continue
            sym = extract_future_symbol(held_code)
            if sym not in FUTURE_EXCHANGE:
                continue
            dom = get_active_dominant_contract(sym, context.current_dt, current_data)
            if dom and dom != held_code:
                order_target(held_code, 0, side='long', pindex=pindex)
                order_target(dom, lots, side='long', pindex=pindex)
                if g.verbose:
                    log.info('[%s] 期货换月移仓(p%d): %s -> %s (%d 手)' % (
                        context.current_dt.strftime('%Y-%m-%d'), pindex, held_code, dom, lots
                    ))


# ==============================================================================
# ERC 权重计算与三账户再平衡 + 银华日利现金生息
# ==============================================================================

def compute_erc_weights(context, current_data):
    today_str = context.current_dt.strftime('%Y-%m-%d')

    cand_futs = set([CN_EQUITY_FUT, GOLD_FUT] + BASE_BOND_FUTS + COMMODITY_FUTS)
    if g.enable_duration_upgrade and today_str >= g.duration_upgrade_date:
        cand_futs.update(UPGRADED_BOND_FUTS)

    valid_fut_cont = {}
    for sym in sorted(cand_futs):
        if get_active_dominant_contract(sym, context.current_dt, current_data):
            valid_fut_cont[sym] = future_cont_code(sym)

    query_codes = list(valid_fut_cont.values())
    if is_listed_etf(US_EQUITY_ETF, context.current_dt):
        query_codes.append(US_EQUITY_ETF)

    if not query_codes:
        return {}, {}

    ret_series_map = fetch_return_series(
        sorted(set(query_codes)),
        end_date=context.previous_date,
        lookback_days=g.cov_lookback_days,
    )

    def has_hist(code):
        return (code in ret_series_map) and (int(np.sum(np.isfinite(ret_series_map[code]))) >= g.min_history_days)

    # 国债期货久期升级判定
    active_bond_syms = list(BASE_BOND_FUTS)
    if (
        g.enable_duration_upgrade
        and today_str >= g.duration_upgrade_date
        and all((s in valid_fut_cont and has_hist(valid_fut_cont[s])) for s in UPGRADED_BOND_FUTS)
    ):
        active_bond_syms = list(UPGRADED_BOND_FUTS)
        if not g.duration_upgraded:
            g.duration_upgraded = True
            if g.verbose:
                log.info('[%s] TL 30年国债期货样本就绪，触发久期升级 -> %s' % (today_str, str(active_bond_syms)))

    # 组装四大类风险预算
    class_members = {
        'equity': [c for c in [valid_fut_cont.get(CN_EQUITY_FUT), US_EQUITY_ETF] if c and has_hist(c)],
        'bond': [valid_fut_cont[s] for s in active_bond_syms if s in valid_fut_cont and has_hist(valid_fut_cont[s])],
        'gold': [valid_fut_cont[GOLD_FUT]] if (GOLD_FUT in valid_fut_cont and has_hist(valid_fut_cont[GOLD_FUT])) else [],
        'commodity': [valid_fut_cont[s] for s in COMMODITY_FUTS if s in valid_fut_cont and has_hist(valid_fut_cont[s])],
    }

    asset_budgets = {}
    for cls_name, members in class_members.items():
        if members:
            per_rb = RISK_BUDGETS[cls_name] / len(members)
            for m in members:
                asset_budgets[m] = asset_budgets.get(m, 0.0) + per_rb

    if not asset_budgets:
        return {}, {}

    active_codes = sorted(asset_budgets.keys())
    budgets = [asset_budgets[c] for c in active_codes]
    cov = estimate_shrunk_covariance(active_codes, ret_series_map, g.min_history_days, g.corr_shrinkage)
    raw_weights = solve_risk_budget_weights(cov, budgets)

    spot_w = {}
    fut_w = {}
    for code, w in zip(active_codes, raw_weights):
        if code.endswith('.XSHG') or code.endswith('.XSHE'):
            spot_w[code] = float(w)
        else:
            fut_w[extract_future_symbol(code)] = float(w)

    return spot_w, fut_w


def rebalance(context):
    current_data = get_current_data()
    spot_w, fut_w = compute_erc_weights(context, current_data)
    if not spot_w and not fut_w:
        return

    total_value = context.portfolio.total_value

    # 1. 计算现货（标普500ETF）目标市值与各期货主力目标手数
    spot_target_values = {
        code: total_value * g.target_leverage * w
        for code, w in spot_w.items()
    }

    target_fut_lots = {1: {}, 2: {}}
    est_margin = {1: 0.0, 2: 0.0}
    for sym, w in fut_w.items():
        dom = get_active_dominant_contract(sym, context.current_dt, current_data)
        if not dom:
            continue
        price = current_data[dom].last_price
        unit_val = price * FUTURE_MULTIPLIER[sym]
        tgt_notional = total_value * g.target_leverage * w
        lots = int(round(tgt_notional / unit_val))
        pidx = future_pindex(sym)
        target_fut_lots[pidx][dom] = lots
        est_margin[pidx] += lots * unit_val * FUTURES_MARGIN_RATE

    # 2. 先平掉两个期货子账户中的非目标合约或减仓，释放保证金
    for pidx in (1, 2):
        lpos = context.subportfolios[pidx].long_positions
        for held_code in list(lpos.keys()):
            cur_lots = lpos[held_code].total_amount
            tgt_lots = target_fut_lots[pidx].get(held_code, 0)
            if cur_lots > tgt_lots:
                order_target(held_code, tgt_lots, side='long', pindex=pidx)

    # 3. 现货子账户若超配标普500则先卖出释放现金
    stock_sub = context.subportfolios[0]
    for code, tgt_val in spot_target_values.items():
        if not is_tradable_etf(code, context.current_dt, current_data):
            continue
        cur_val = stock_sub.positions[code].value if code in stock_sub.positions else 0.0
        diff_val = tgt_val - cur_val
        if diff_val < 0 and abs(diff_val) >= max(g.min_trade_value, current_data[code].last_price * 100.0):
            if (not g.initialized_positions) or (abs(diff_val) / total_value >= g.min_weight_diff):
                if current_data[code].last_price > current_data[code].low_limit:
                    order_target_value(code, tgt_val, pindex=0)

    # 4. 计算两个期货子账户所需现金安全垫
    desired_fut_eq = {
        1: max(est_margin[1] * FUT_MARGIN_BUFFER, total_value * FIN_FUT_MIN_RATIO),
        2: max(est_margin[2] * FUT_MARGIN_BUFFER, total_value * COM_FUT_MIN_RATIO),
    }

    # 计算现货子账户总现金需求（含买入标普500 + 补足两个期货子账户）
    need_to_fut = {
        pidx: desired_fut_eq[pidx] - context.subportfolios[pidx].total_value
        for pidx in (1, 2)
    }
    spot_buy_need = _py_sum(
        max(0.0, tgt_val - (stock_sub.positions[c].value if c in stock_sub.positions else 0.0))
        for c, tgt_val in spot_target_values.items()
    )
    total_cash_need_in_p0 = spot_buy_need + max(0.0, need_to_fut[1]) + max(0.0, need_to_fut[2]) + total_value * MMF_CASH_RESERVE_RATIO

    # 若 pindex=0 活期现金不够，先按需卖出银华日利（511880）变现
    if ENABLE_MMF_SWEEP and MMF_ETF in stock_sub.positions and stock_sub.positions[MMF_ETF].total_amount > 0:
        shortfall = total_cash_need_in_p0 - context.subportfolios[0].available_cash
        if shortfall > 10000.0 and is_tradable_etf(MMF_ETF, context.current_dt, current_data):
            cur_mmf_val = stock_sub.positions[MMF_ETF].value
            new_mmf_val = max(0.0, cur_mmf_val - shortfall * 1.01)
            order_target_value(MMF_ETF, new_mmf_val, pindex=0)

    # 5. 在 pindex=0 与期货子账户 (1, 2) 间划转资金
    for pidx in (1, 2):
        need = need_to_fut[pidx]
        if need > 10000.0:
            cap0 = getattr(context.subportfolios[0], 'transferable_cash', context.subportfolios[0].available_cash)
            xfer = min(need, max(0.0, cap0 - 10000.0))
            if xfer > 10000.0:
                transfer_cash(0, pidx, xfer)
        elif need < -10000.0:
            cap_f = getattr(context.subportfolios[pidx], 'transferable_cash', context.subportfolios[pidx].available_cash)
            xfer = min(-need, max(0.0, cap_f - est_margin[pidx] * 2.0))
            if xfer > 10000.0:
                transfer_cash(pidx, 0, xfer)

    # 6. 执行两个期货子账户的加仓/开仓
    for pidx in (1, 2):
        lpos = context.subportfolios[pidx].long_positions
        for dom_code, tgt_lots in sorted(target_fut_lots[pidx].items()):
            cur_lots = lpos[dom_code].total_amount if dom_code in lpos else 0
            if tgt_lots > cur_lots:
                order_target(dom_code, tgt_lots, side='long', pindex=pidx)

    # 7. 执行标普500ETF买入
    for code, tgt_val in spot_target_values.items():
        if not is_tradable_etf(code, context.current_dt, current_data):
            continue
        cur_val = context.subportfolios[0].positions[code].value if code in context.subportfolios[0].positions else 0.0
        diff_val = tgt_val - cur_val
        if diff_val > 0 and diff_val >= max(g.min_trade_value, current_data[code].last_price * 100.0):
            if (not g.initialized_positions) or (diff_val / total_value >= g.min_weight_diff):
                if current_data[code].last_price < current_data[code].high_limit:
                    if context.subportfolios[0].available_cash >= current_data[code].last_price * 100.0:
                        order_target_value(code, tgt_val, pindex=0)

    # 8. 闲置现金全部自动归集进无风险货币 ETF（银华日利 511880）生息
    if ENABLE_MMF_SWEEP and is_tradable_etf(MMF_ETF, context.current_dt, current_data):
        avail0 = context.subportfolios[0].available_cash
        reserve = total_value * MMF_CASH_RESERVE_RATIO
        excess_cash = avail0 - reserve
        if excess_cash > max(100000.0, total_value * 0.01):
            cur_mmf_val = context.subportfolios[0].positions[MMF_ETF].value if MMF_ETF in context.subportfolios[0].positions else 0.0
            order_target_value(MMF_ETF, cur_mmf_val + excess_cash, pindex=0)

    g.initialized_positions = True

    if g.verbose:
        mmf_val = context.subportfolios[0].positions[MMF_ETF].value if MMF_ETF in context.subportfolios[0].positions else 0.0
        fut_summary = ', '.join([
            '%s:%d手' % (d.split('.')[0], lots)
            for pidx in (1, 2) for d, lots in sorted(target_fut_lots[pidx].items()) if lots > 0
        ])
        log.info('[%s] v6亿级全期货2x再平衡 | 总净值:%.0f万 | 银华日利:%.1f%% | 期货:%s' % (
            context.current_dt.strftime('%Y-%m-%d'),
            total_value / 10000.0,
            mmf_val / total_value * 100.0,
            fut_summary,
        ))


# ==============================================================================
# 监控与指标记录
# ==============================================================================

def record_asset_exposures(context):
    total_value = context.portfolio.total_value
    if total_value <= 0:
        return

    stock_pos = context.subportfolios[0].positions
    fin_pos = context.subportfolios[1].long_positions
    com_pos = context.subportfolios[2].long_positions

    equity_notional = stock_pos[US_EQUITY_ETF].value if US_EQUITY_ETF in stock_pos else 0.0
    bond_notional = 0.0
    for code, pos in fin_pos.items():
        if pos.total_amount <= 0:
            continue
        sym = extract_future_symbol(code)
        val = pos.total_amount * pos.price * FUTURE_MULTIPLIER.get(sym, 1.0)
        if sym == CN_EQUITY_FUT:
            equity_notional += val
        else:
            bond_notional += val

    gold_notional = 0.0
    comm_notional = 0.0
    for code, pos in com_pos.items():
        if pos.total_amount <= 0:
            continue
        sym = extract_future_symbol(code)
        val = pos.total_amount * pos.price * FUTURE_MULTIPLIER.get(sym, 1.0)
        if sym == GOLD_FUT:
            gold_notional += val
        else:
            comm_notional += val

    mmf_val = stock_pos[MMF_ETF].value if MMF_ETF in stock_pos else 0.0

    record(
        equity_pct=round(equity_notional / total_value * 100.0, 2),
        bond_pct=round(bond_notional / total_value * 100.0, 2),
        gold_pct=round(gold_notional / total_value * 100.0, 2),
        commodity_pct=round(comm_notional / total_value * 100.0, 2),
        mmf_pct=round(mmf_val / total_value * 100.0, 2),
    )
