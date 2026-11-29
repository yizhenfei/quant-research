# -*- coding: utf-8 -*-
"""
达利欧全天候策略（All Weather Portfolio）— 聚宽 v5（ETF现货 + 国债期货双账户 · 2倍杠杆 ERC 版）

策略概述：
    在 v4（完整协方差矩阵 · 四大类 25/25/25/25 严格等风险贡献）底座上，
    采用“股票/ETF 现货子账户 (pindex=0) + 中金所金融期货子账户 (pindex=1)”双账户架构：
    - 股票（沪深300+标普500）、黄金、大宗商品在 pindex=0 以场内 ETF 现货持有（高颗粒度、零融资利息）；
    - 国债大类在 pindex=1 以中金所国债期货主力合约（升级前 T+TF，TL上市满样本后升级为 TL+T）承载；
    - 目标总杠杆倍数 TARGET_LEVERAGE = 2.0x（总名义敞口 = 2.0 * 总净值），
      每日开盘自动检测国债期货主力合约换月并平滑移仓，每月首个交易日再平衡并自动在两账户间划转现金。

推荐聚宽回测设置：
    - 回测区间：2020-01-01 至 2026-11-27
    - 初始资金：2,000,000 元（200万）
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

# 杠杆与双账户资金配置
TARGET_LEVERAGE = 2.0         # 目标总名义杠杆倍数（2.0x => 200万本金对应约400万总名义敞口）
INIT_STOCK_CASH_RATIO = 0.65  # 初始划入股票/ETF现货子账户的资金比例（65% = 130万）
MIN_FUTURES_CASH_RATIO = 0.22 # 期货子账户最低保留现金占总净值比例（22% ≈ 44万，远高于约10万的保证金）
MAX_SPOT_VALUE_RATIO = 0.76   # 现货ETF总市值上限（不超过总净值的76%，确保零两融且期货保证金充裕）
FUTURES_MARGIN_BUFFER = 3.5   # 期货子账户现金至少覆盖预估保证金的倍数

# 四大类目标风险预算（总和 = 1.0，大类内可用标的等分风险预算）
SPOT_RISK_ALLOCATION = {
    'equity': {
        'risk_budget': 0.25,
        'etfs': [
            '510300.XSHG',  # 沪深300ETF
            '513500.XSHG',  # 标普500ETF
        ],
    },
    'gold': {
        'risk_budget': 0.25,
        'etfs': ['518880.XSHG'],  # 黄金ETF
    },
    'commodity': {
        'risk_budget': 0.25,
        'etfs': [
            '159985.XSHE',  # 豆粕ETF
            '159980.XSHE',  # 有色ETF
            '159981.XSHE',  # 能源化工ETF
        ],
    },
}

# 国债期货配置（归属 pindex=1 金融期货子账户，风险预算 25%）
BOND_RISK_BUDGET = 0.25
BASE_BOND_FUTURES = ['T', 'TF']          # 升级前：10年期国债期货(T) + 5年期国债期货(TF)
ENABLE_DURATION_UPGRADE = True
DURATION_UPGRADE_DATE = '2023-05-01'     # TL(30年国债期货)于2023-04-21上市，满15日样本后自动切换
UPGRADED_BOND_FUTURES = ['TL', 'T']      # 升级后：30年期国债期货(TL) + 10年期国债期货(T)

# 中金所国债期货合约乘数（面值100万，报价为百元净价，乘数均为10000）及保证金率
BOND_FUTURE_MULTIPLIER = 10000.0
FUTURES_MARGIN_RATE = 0.035   # 显式设定国债期货保证金率 3.5%（覆盖聚宽 index_futures 默认的 15% 股指保证金率）
BOND_FUTURE_EST_MARGIN = {
    'TF': FUTURES_MARGIN_RATE,
    'T': FUTURES_MARGIN_RATE,
    'TL': FUTURES_MARGIN_RATE,
}

# 风险模型参数（严格基于前一日收盘历史数据，无未来函数）
COV_LOOKBACK_DAYS = 120       # 滚动协方差窗口（120交易日）
MIN_HISTORY_DAYS = 15         # 新上市标的进入协方差矩阵所需最少有效日收益率天数
CORR_SHRINKAGE = 0.10         # 相关系数矩阵向单位阵收缩比例

# 再平衡设置
REBALANCE_MONTHDAY = 1        # 每月首个交易日再平衡
MIN_TRADE_VALUE = 1000.0      # 现货最小调仓金额（元）
MIN_WEIGHT_DIFF = 0.005       # 现货最小权重偏离阈值（相对总净值 0.5%）

# 交易成本与基准
BENCHMARK_CODE = '000300.XSHG'
ETF_COMMISSION_RATE = 0.0002
ETF_MIN_COMMISSION = 5.0
ETF_SLIPPAGE_RATE = 0.001

FUT_COMMISSION_RATE = 0.000003  # 国债期货约3元/手（按100万面值约万0.03），设min_commission=3
FUT_MIN_COMMISSION = 3.0
FUT_SLIPPAGE_RATE = 0.0005      # 0.05%比例滑点（约0.05元/点）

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

    # 创建双子账户：pindex=0 股票/ETF现货，pindex=1 中金所金融期货（国债期货）
    total_cash = context.portfolio.starting_cash
    stock_cash = total_cash * INIT_STOCK_CASH_RATIO
    futures_cash = total_cash - stock_cash
    set_subportfolios([
        SubPortfolioConfig(cash=stock_cash, type='stock'),
        SubPortfolioConfig(cash=futures_cash, type='index_futures'),
    ])

    # 设置 ETF 交易成本与滑点
    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0,
            open_commission=ETF_COMMISSION_RATE,
            close_commission=ETF_COMMISSION_RATE,
            close_today_commission=0,
            min_commission=ETF_MIN_COMMISSION,
        ),
        type='fund',
    )
    set_slippage(PriceRelatedSlippage(ETF_SLIPPAGE_RATE), type='fund')

    # 设置金融期货（国债期货）交易成本与滑点（平今免手续费）
    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0,
            open_commission=FUT_COMMISSION_RATE,
            close_commission=FUT_COMMISSION_RATE,
            close_today_commission=0,
            min_commission=FUT_MIN_COMMISSION,
        ),
        type='index_futures',
    )
    set_slippage(PriceRelatedSlippage(FUT_SLIPPAGE_RATE), type='index_futures')

    # 校验风险预算总和
    total_rb = _py_sum(cfg['risk_budget'] for cfg in SPOT_RISK_ALLOCATION.values()) + BOND_RISK_BUDGET
    if abs(total_rb - 1.0) > 1e-6:
        raise ValueError('风险预算之和必须为 1.0，当前为: %.6f' % total_rb)

    g.spot_risk_allocation = SPOT_RISK_ALLOCATION
    g.bond_risk_budget = BOND_RISK_BUDGET
    g.base_bond_futures = BASE_BOND_FUTURES
    g.enable_duration_upgrade = ENABLE_DURATION_UPGRADE
    g.duration_upgrade_date = DURATION_UPGRADE_DATE
    g.upgraded_bond_futures = UPGRADED_BOND_FUTURES
    g.duration_upgraded = False

    g.target_leverage = TARGET_LEVERAGE
    g.min_futures_cash_ratio = MIN_FUTURES_CASH_RATIO
    g.max_spot_value_ratio = MAX_SPOT_VALUE_RATIO
    g.futures_margin_buffer = FUTURES_MARGIN_BUFFER

    g.cov_lookback_days = COV_LOOKBACK_DAYS
    g.min_history_days = MIN_HISTORY_DAYS
    g.corr_shrinkage = CORR_SHRINKAGE
    g.min_trade_value = MIN_TRADE_VALUE
    g.min_weight_diff = MIN_WEIGHT_DIFF
    g.verbose = VERBOSE_LOG
    g.initialized_positions = False

    # 每日开盘检查国债期货主力合约换月并平滑移仓
    run_daily(
        roll_futures_if_needed,
        time='open',
        reference_security=BENCHMARK_CODE,
    )

    # 每月首个交易日开盘执行全组合 ERC 再平衡
    run_monthly(
        rebalance,
        monthday=REBALANCE_MONTHDAY,
        time='open',
        reference_security=BENCHMARK_CODE,
    )

    # 每日收盘后记录四大类资产的名义敞口占比（相对总净值，合计接近200%）
    run_daily(
        record_asset_exposures,
        time='after_close',
        reference_security=BENCHMARK_CODE,
    )


# ==============================================================================
# 工具函数：标的检查与国债期货主力识别
# ==============================================================================

def future_cont_code(symbol):
    """品种代码转主力连续合约代码（如 'T' -> 'T9999.CCFX'）。"""
    return '%s9999.CCFX' % symbol


def extract_future_symbol(contract_code):
    """从合约代码提取品种前缀（如 'TL2309.CCFX' -> 'TL'）。"""
    m = re.match(r'^([A-Z]+)', contract_code)
    return m.group(1) if m else ''


def get_active_dominant_contract(symbol, current_dt, current_data):
    """获取当前交易日该国债期货品种的主力合约代码（确保可交易）。"""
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
    """检查 ETF 是否已上市且未退市。"""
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
    """检查 ETF 当日是否可下单交易。"""
    if not is_listed_etf(code, current_dt):
        return False

    data = current_data[code]
    if data.paused:
        return False
    if data.last_price is None or math.isnan(data.last_price) or data.last_price <= 0:
        return False

    return True


# ==============================================================================
# 协方差估计与 Spinu (2013) 凸优化 ERC 求解器
# ==============================================================================

def fetch_return_series(codes, end_date, lookback_days):
    """
    拉取截至前一日（无未来函数）的前复权日收益率序列。
    同时兼容场内 ETF 代码与期货主力连续代码（如 T9999.CCFX）。
    对期货连续合约自动过滤偶发的跨月跳空异常值（|r| > 0.04）。
    """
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
            if code.endswith('.CCFX'):
                # 过滤主力连续合约换月当天的异常跳空点（国债期货单日涨跌停板为2%~3.5%）
                valid_idx = np.where(np.isfinite(arr))[0]
                if len(valid_idx) > 0:
                    bad = valid_idx[np.abs(arr[valid_idx]) > 0.04]
                    arr[bad] = np.nan
            series_map[code] = arr
        else:
            series_map[code] = np.full(lookback_days, np.nan)
    return series_map


def estimate_shrunk_covariance(codes, ret_series_map, min_obs, shrinkage):
    """构建严格对称正定（SPD）的收缩日收益率协方差矩阵。"""
    n = len(codes)
    vols = np.zeros(n)
    for i, c in enumerate(codes):
        r = ret_series_map[c]
        valid = r[~np.isnan(r)]
        vol = np.std(valid, ddof=1) if len(valid) >= 2 else 0.01
        vols[i] = max(float(vol), 1e-5)

    corr = np.eye(n)
    for i in range(n):
        ri = ret_series_map[codes[i]]
        for j in range(i + 1, n):
            rj = ret_series_map[codes[j]]
            mask = (~np.isnan(ri)) & (~np.isnan(rj))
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
    """Spinu (2013) 凸坐标下降法精确求解满足 RC_i = b_i 的风险平价权重。"""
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
# 国债期货每日移仓换月
# ==============================================================================

def roll_futures_if_needed(context):
    """每日开盘检查期货子账户持仓：若主力合约已切换，则平旧开新保持手数不变。"""
    fut_positions = context.subportfolios[1].long_positions
    if not fut_positions:
        return

    current_data = get_current_data()
    for held_code in list(fut_positions.keys()):
        pos = fut_positions[held_code]
        lots = pos.total_amount
        if lots <= 0:
            continue

        symbol = extract_future_symbol(held_code)
        if not symbol:
            continue

        dom = get_active_dominant_contract(symbol, context.current_dt, current_data)
        if dom and dom != held_code:
            # 先平旧合约释放保证金，再开新主力合约
            order_target(held_code, 0, side='long', pindex=1)
            order_target(dom, lots, side='long', pindex=1)
            if g.verbose:
                log.info('[%s] 国债期货换月移仓: %s -> %s (%d 手)' % (
                    context.current_dt.strftime('%Y-%m-%d'), held_code, dom, lots
                ))


# ==============================================================================
# 核心 ERC 权重计算与双账户月度再平衡
# ==============================================================================

def compute_erc_weights(context, current_data):
    """
    计算当期每个 ETF 与国债期货品种的 ERC 归一化权重（总和 = 1.0）。
    返回: (spot_weights_dict, bond_future_weights_dict)
    """
    today_str = context.current_dt.strftime('%Y-%m-%d')

    # 1. 收集候选现货 ETF
    spot_candidates = []
    for cfg in g.spot_risk_allocation.values():
        for c in cfg['etfs']:
            if is_listed_etf(c, context.current_dt):
                spot_candidates.append(c)

    # 2. 收集候选国债期货主力连续代码
    fut_symbols = set(g.base_bond_futures)
    if g.enable_duration_upgrade and today_str >= g.duration_upgrade_date:
        fut_symbols.update(g.upgraded_bond_futures)

    valid_fut_cont = {}
    for sym in sorted(fut_symbols):
        dom = get_active_dominant_contract(sym, context.current_dt, current_data)
        if dom:
            valid_fut_cont[sym] = future_cont_code(sym)

    all_query_codes = sorted(set(spot_candidates) | set(valid_fut_cont.values()))
    if not all_query_codes:
        return {}, {}

    ret_series_map = fetch_return_series(
        all_query_codes,
        end_date=context.previous_date,
        lookback_days=g.cov_lookback_days,
    )

    def has_enough_history(code):
        if code not in ret_series_map:
            return False
        return int(np.sum(~np.isnan(ret_series_map[code]))) >= g.min_history_days

    # 3. 确定当前生效的国债期货池（TL 满15日历史样本后从 [T, TF] 升级为 [TL, T]）
    active_bond_syms = list(g.base_bond_futures)
    if (
        g.enable_duration_upgrade
        and today_str >= g.duration_upgrade_date
        and all(
            (s in valid_fut_cont and has_enough_history(valid_fut_cont[s]))
            for s in g.upgraded_bond_futures
        )
    ):
        active_bond_syms = list(g.upgraded_bond_futures)
        if not g.duration_upgraded:
            g.duration_upgraded = True
            if g.verbose:
                log.info('[%s] TL 30年国债期货样本就绪，触发久期升级: 国债期货池 -> %s' % (
                    today_str, str(active_bond_syms)
                ))

    # 4. 组装风险预算向量 b_i
    asset_budgets = {}
    for cls_name, cfg in g.spot_risk_allocation.items():
        valid_etfs = [c for c in cfg['etfs'] if is_listed_etf(c, context.current_dt) and has_enough_history(c)]
        if valid_etfs:
            per_rb = cfg['risk_budget'] / len(valid_etfs)
            for c in valid_etfs:
                asset_budgets[c] = asset_budgets.get(c, 0.0) + per_rb

    valid_bond_conts = [
        valid_fut_cont[s] for s in active_bond_syms
        if s in valid_fut_cont and has_enough_history(valid_fut_cont[s])
    ]
    if valid_bond_conts:
        per_rb = g.bond_risk_budget / len(valid_bond_conts)
        for cont in valid_bond_conts:
            asset_budgets[cont] = asset_budgets.get(cont, 0.0) + per_rb

    if not asset_budgets:
        return {}, {}

    active_codes = sorted(asset_budgets.keys())
    budgets = [asset_budgets[c] for c in active_codes]
    cov = estimate_shrunk_covariance(
        active_codes,
        ret_series_map,
        min_obs=g.min_history_days,
        shrinkage=g.corr_shrinkage,
    )
    raw_weights = solve_risk_budget_weights(cov, budgets)

    spot_weights = {}
    bond_fut_weights = {}
    for code, w in zip(active_codes, raw_weights):
        if code.endswith('.CCFX'):
            sym = extract_future_symbol(code)
            bond_fut_weights[sym] = float(w)
        else:
            spot_weights[code] = float(w)

    return spot_weights, bond_fut_weights


def allocate_bond_future_lots(bond_fut_weights, total_value, target_leverage, current_dt, current_data):
    """
    将国债期货目标名义敞口转为最优整数手数：
    1. 先分别计算连续目标手数（通常合计 2~4 手）；
    2. 在上下取整组合中搜索总名义敞口最接近目标总国债敞口且比例最贴近的整数手数组合，
       有效降低 200万资金下百万元单手合约的取整偏差。
    """
    syms = sorted(bond_fut_weights.keys())
    dom_map = {}
    unit_notional = {}
    target_notional = {}

    for sym in syms:
        dom = get_active_dominant_contract(sym, current_dt, current_data)
        if not dom:
            continue
        price = current_data[dom].last_price
        dom_map[sym] = dom
        unit_notional[sym] = price * BOND_FUTURE_MULTIPLIER
        target_notional[sym] = total_value * target_leverage * bond_fut_weights[sym]

    valid_syms = sorted(dom_map.keys())
    if not valid_syms:
        return {}

    total_tgt_bond = _py_sum(target_notional.values())

    # 针对 1~2 个国债期货品种做精确整数手数网格搜索（最多 2^2 = 4 种候选）
    candidates = [{}]
    for sym in valid_syms:
        exact_lots = target_notional[sym] / unit_notional[sym]
        fl = int(math.floor(exact_lots))
        ce = int(math.ceil(exact_lots))
        opts = sorted(set([max(0, fl), max(0, ce)]))
        new_cands = []
        for cand in candidates:
            for k in opts:
                nc = dict(cand)
                nc[sym] = k
                new_cands.append(nc)
        candidates = new_cands

    best_cand = None
    best_loss = float('inf')
    for cand in candidates:
        tot_act = _py_sum(cand[s] * unit_notional[s] for s in valid_syms)
        # 主目标：总国债敞口误差最小；次目标：各品种偏离误差最小
        tot_err = abs(tot_act - total_tgt_bond)
        per_err = _py_sum(abs(cand[s] * unit_notional[s] - target_notional[s]) for s in valid_syms)
        loss = tot_err * 2.0 + per_err
        if loss < best_loss:
            best_loss = loss
            best_cand = cand

    return {dom_map[s]: best_cand[s] for s in valid_syms}


def rebalance(context):
    """月度双账户再平衡：先减仓 -> 两账户间划转现金 -> 调国债期货 -> 买现货ETF。"""
    current_data = get_current_data()
    spot_w, bond_fut_w = compute_erc_weights(context, current_data)
    if not spot_w and not bond_fut_w:
        log.warn('[%s] 无可配置标的，跳过本期再平衡' % context.current_dt.strftime('%Y-%m-%d'))
        return

    total_value = context.portfolio.total_value
    stock_sub = context.subportfolios[0]
    fut_sub = context.subportfolios[1]

    # 1. 计算杠杆后的现货目标市值（若超过现货上限则等比压帽，保证不借两融且期货保证金充裕）
    raw_spot_ratio = _py_sum(spot_w.values()) * g.target_leverage
    spot_scale = g.target_leverage
    if raw_spot_ratio > g.max_spot_value_ratio and raw_spot_ratio > 0:
        spot_scale = g.max_spot_value_ratio / _py_sum(spot_w.values())

    spot_target_values = {
        code: total_value * spot_scale * w
        for code, w in spot_w.items()
    }

    # 2. 计算国债期货目标合约及手数
    target_fut_lots = allocate_bond_future_lots(
        bond_fut_w, total_value, g.target_leverage, context.current_dt, current_data
    )

    # 3. 期货子账户先平掉非目标合约或减仓，释放保证金
    for held_code in list(fut_sub.long_positions.keys()):
        cur_lots = fut_sub.long_positions[held_code].total_amount
        tgt_lots = target_fut_lots.get(held_code, 0)
        if cur_lots > tgt_lots:
            order_target(held_code, tgt_lots, side='long', pindex=1)

    # 4. 现货子账户先清仓非目标标的，并卖出超配现货释放现金
    for code in list(stock_sub.positions.keys()):
        if code not in spot_target_values and stock_sub.positions[code].total_amount > 0:
            if not current_data[code].paused:
                order_target_value(code, 0, pindex=0)

    spot_sells = []
    spot_buys = []
    for code, tgt_val in spot_target_values.items():
        if not is_tradable_etf(code, context.current_dt, current_data):
            continue
        cur_val = stock_sub.positions[code].value if code in stock_sub.positions else 0.0
        diff_val = tgt_val - cur_val
        diff_w = abs(diff_val) / total_value if total_value > 0 else 0.0
        min_lot_value = current_data[code].last_price * 100.0

        if abs(diff_val) < min_lot_value:
            continue
        if g.initialized_positions and (
            abs(diff_val) < g.min_trade_value or diff_w < g.min_weight_diff
        ):
            continue

        if diff_val < 0:
            spot_sells.append((code, tgt_val, diff_val))
        elif diff_val > 0:
            spot_buys.append((code, tgt_val, diff_val))

    spot_sells.sort(key=lambda x: x[2])
    for code, tgt_val, _ in spot_sells:
        data = current_data[code]
        if data.last_price <= data.low_limit:
            continue
        order_target_value(code, tgt_val, pindex=0)

    # 5. 计算期货账户所需安全资金，并在两子账户间自动划转现金（transfer_cash）
    est_margin = 0.0
    for dom_code, lots in target_fut_lots.items():
        if lots > 0:
            sym = extract_future_symbol(dom_code)
            price = current_data[dom_code].last_price
            est_margin += lots * price * BOND_FUTURE_MULTIPLIER * BOND_FUTURE_EST_MARGIN.get(sym, 0.04)

    desired_fut_equity = max(
        est_margin * g.futures_margin_buffer,
        total_value * g.min_futures_cash_ratio,
    )
    fut_equity = context.subportfolios[1].total_value
    need_to_fut = desired_fut_equity - fut_equity

    if need_to_fut > 1000.0:
        stock_xfer_cap = getattr(context.subportfolios[0], 'transferable_cash', context.subportfolios[0].available_cash)
        xfer = min(need_to_fut, max(0.0, stock_xfer_cap - 1000.0))
        if xfer > 1000.0:
            transfer_cash(0, 1, xfer)
    elif need_to_fut < -1000.0:
        fut_xfer_cap = getattr(context.subportfolios[1], 'transferable_cash', context.subportfolios[1].available_cash)
        # 仅划出已结算可出金且超出保证金安全垫的多余现金给现货子账户
        xfer = min(-need_to_fut, max(0.0, fut_xfer_cap - est_margin * 2.5))
        if xfer > 1000.0:
            transfer_cash(1, 0, xfer)

    # 6. 期货子账户执行加仓/开仓
    for dom_code, tgt_lots in sorted(target_fut_lots.items()):
        cur_lots = (
            context.subportfolios[1].long_positions[dom_code].total_amount
            if dom_code in context.subportfolios[1].long_positions else 0
        )
        if tgt_lots > cur_lots:
            order_target(dom_code, tgt_lots, side='long', pindex=1)

    # 7. 现货子账户执行买入（按缺口从大到小，现金不足1手时跳过）
    spot_buys.sort(key=lambda x: x[2], reverse=True)
    for code, tgt_val, _ in spot_buys:
        data = current_data[code]
        if data.last_price >= data.high_limit:
            continue
        if context.subportfolios[0].available_cash < data.last_price * 100.0:
            continue
        order_target_value(code, tgt_val, pindex=0)

    g.initialized_positions = True

    if g.verbose:
        spot_str = ', '.join([
            '%s:%.1f%%' % (c[:6], v / total_value * 100.0)
            for c, v in sorted(spot_target_values.items())
        ])
        fut_str = ', '.join([
            '%s:%d手(%.1f%%)' % (
                d.split('.')[0],
                lots,
                lots * current_data[d].last_price * BOND_FUTURE_MULTIPLIER / total_value * 100.0,
            )
            for d, lots in sorted(target_fut_lots.items())
        ])
        log.info('[%s] v5双账户2x再平衡 | 总净值:%.0f | 现货:%s | 国债期货:%s' % (
            context.current_dt.strftime('%Y-%m-%d'), total_value, spot_str, fut_str
        ))


# ==============================================================================
# 监控与指标记录
# ==============================================================================

def record_asset_exposures(context):
    """收盘后记录四大类资产的实际名义敞口占比（相对总净值，2x杠杆下合计约200%）。"""
    total_value = context.portfolio.total_value
    if total_value <= 0:
        return

    stock_pos = context.subportfolios[0].positions
    fut_pos = context.subportfolios[1].long_positions

    equity_val = _py_sum(
        stock_pos[c].value for c in g.spot_risk_allocation['equity']['etfs']
        if c in stock_pos
    )
    gold_val = _py_sum(
        stock_pos[c].value for c in g.spot_risk_allocation['gold']['etfs']
        if c in stock_pos
    )
    comm_val = _py_sum(
        stock_pos[c].value for c in g.spot_risk_allocation['commodity']['etfs']
        if c in stock_pos
    )
    bond_notional = _py_sum(
        pos.total_amount * pos.price * BOND_FUTURE_MULTIPLIER
        for pos in fut_pos.values()
        if pos.total_amount > 0
    )

    record(
        equity_pct=round(equity_val / total_value * 100.0, 2),
        bond_pct=round(bond_notional / total_value * 100.0, 2),
        gold_pct=round(gold_val / total_value * 100.0, 2),
        commodity_pct=round(comm_val / total_value * 100.0, 2),
    )
