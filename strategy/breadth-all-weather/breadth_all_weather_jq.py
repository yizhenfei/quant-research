# -*- coding: utf-8 -*-
"""
A股冰点宽度 + 达利欧全天候 v5（ETF现货 + 国债期货 2x）组合策略（聚宽日频版）

核心设计原则（冰点宽度信号为先、持仓优先级更高）：
1. 信号与持仓优先级：
   - 冰点宽度抄底策略（Market Breadth v2，全A股 Breadth_20）拥有最高信号与持仓优先级。
   - 当冰点策略处于防守/警戒态（DEFENSE / ARMED）时，资金由达利欧全天候 v5（ERC 25/25/25/25，
     股票/黄金/商品 ETF 现货 + 中金所国债期货 2x 杠杆）全权托管，替代原冰点策略单一国债 ETF 底仓。
   - 当冰点策略触发右侧拐头进攻信号（ENTER_OFFENSE）时，立即抢占仓位买入中证1000 ETF（512100.XSHG），
     并在进攻持仓期间暂停全天候月度再平衡，直至冰点策略触发退出信号（5% 峰值回撤 / Stage 1 跌破 MA10 /
     Stage 2 跌破 MA20）后清仓中证1000 ETF，立即切回全天候 v5 并进入 3 日冷却期。

2. 两种优先抢占模式（通过 OVERLAY_MODE 切换，便于对比验证）：
   - 'EXCLUSIVE'（默认，100% 独占切换）：
     触发进攻时清仓全天候全部现货 ETF 与国债期货，将期货子账户可划转现金划回现货账户，
     全仓买入中证1000 ETF（若当日平仓保证金 T+1 结算，次日开盘自动补扫入场）；
     退出进攻时清仓中证1000 ETF，立即重建全天候 v5（若当日卖股资金 T+1 结算，次日开盘自动补划保证金并补齐期货）。
   - 'SPOT_OVERRIDE'（现货全权抢占 + 保留国债期货底仓）：
     触发进攻时清仓全天候现货 ETF，将现货子账户全部可用资金（约 75%~78%）买入中证1000 ETF，
     同时保留期货子账户的国债期货多头底仓（每日仍正常换月移仓）；
     退出进攻时清仓中证1000 ETF，立即恢复全天候现货 ETF 与双账户再平衡。

推荐聚宽回测设置（与全天候 v5 严格对齐）：
   - 回测区间：2020-01-01 至 2026-11-27（主验证窗口）；2022-01-01 至 2024-08-31（熊市压力测试）
   - 初始资金：2,000,000 元（200万）
   - 回测频率：天（日线，daily）
"""

from jqdata import *
import builtins
import math
import re
import numpy as np
import pandas as pd

_py_sum = builtins.sum


# ==============================================================================
# 组合与优先模式参数区
# ==============================================================================

# 优先组合模式：'EXCLUSIVE'（100% 独占切换）或 'SPOT_OVERRIDE'（现货抢占 + 保留国债期货）
OVERLAY_MODE = 'EXCLUSIVE'

# ==============================================================================
# 模块一：A股全市场「冰点宽度」策略参数（与定稿版 v2 完全一致）
# ==============================================================================

UNIVERSE = 'ALL_A'
MIN_LISTED_DAYS = 60            # 剔除上市不满 60 个自然日的新股
UNIVERSE_REFRESH_DAYS = 5       # 每 5 个交易日刷新一次非 ST 样本池缓存
BREADTH_MA_WINDOW = 20          # 市场宽度均线周期（20日月线）

OFFENSIVE_ETFS = [
    '512100.XSHG',              # 中证1000ETF（小盘宽基高弹性代表）
]

# 入场参数（默认均衡中心档 11%/14%；可扫参测试极值狙击档 9%/12%）
BREADTH_ENTRY_LOW = 0.11        # 冰点警戒阈值
BREADTH_RECLAIM = 0.14          # 右侧直接站回确认阈值
MIN_REBOUND_STEP = 0.005        # 向上拐头最小回升步长（0.5 个百分点）
COOLDOWN_DAYS = 3               # 退出后冷却期（3 个交易日）

# 离场参数（两阶段趋势跟踪 + 统一 5% 峰值回撤锁利）
BREADTH_CONFIRM_REVERSAL = 0.55 # 宽度突破 55% 确认大级别反转，由 MA10 切换为 MA20
STAGE1_MA_WINDOW = 10           # Stage 1 弱反抽保护均线
STAGE2_MA_WINDOW = 20           # Stage 2 主升浪趋势均线
TRAILING_STOP_PCT = 0.05        # 进攻标的峰值回撤锁利/止损阈值：5%

# ==============================================================================
# 模块二：达利欧全天候 v5（ETF现货 + 国债期货 2x ERC）参数（与定稿版 v5 完全一致）
# ==============================================================================

TARGET_LEVERAGE = 2.0           # 目标总名义杠杆倍数
INIT_STOCK_CASH_RATIO = 0.65    # 初始划入股票/ETF现货子账户的资金比例
MIN_FUTURES_CASH_RATIO = 0.22   # 期货子账户最低保留现金占总净值比例
MAX_SPOT_VALUE_RATIO = 0.76     # 现货ETF总市值上限
FUTURES_MARGIN_BUFFER = 3.5     # 期货子账户现金至少覆盖预估保证金的倍数

SPOT_RISK_ALLOCATION = {
    'equity': {
        'risk_budget': 0.25,
        'etfs': [
            '510300.XSHG',      # 沪深300ETF
            '513500.XSHG',      # 标普500ETF
        ],
    },
    'gold': {
        'risk_budget': 0.25,
        'etfs': ['518880.XSHG'],  # 黄金ETF
    },
    'commodity': {
        'risk_budget': 0.25,
        'etfs': [
            '159985.XSHE',      # 豆粕ETF
            '159980.XSHE',      # 有色ETF
            '159981.XSHE',      # 能源化工ETF
        ],
    },
}

BOND_RISK_BUDGET = 0.25
BASE_BOND_FUTURES = ['T', 'TF']
ENABLE_DURATION_UPGRADE = True
DURATION_UPGRADE_DATE = '2023-05-01'
UPGRADED_BOND_FUTURES = ['TL', 'T']

BOND_FUTURE_MULTIPLIER = 10000.0
FUTURES_MARGIN_RATE = 0.035
BOND_FUTURE_EST_MARGIN = {
    'TF': FUTURES_MARGIN_RATE,
    'T': FUTURES_MARGIN_RATE,
    'TL': FUTURES_MARGIN_RATE,
}

COV_LOOKBACK_DAYS = 120
MIN_HISTORY_DAYS = 15
CORR_SHRINKAGE = 0.10

REBALANCE_MONTHDAY = 1
MIN_TRADE_VALUE = 1000.0
MIN_WEIGHT_DIFF = 0.005
CASH_BUFFER_RATIO = 0.003

# 交易成本与基准（与全天候 v5 保持一致：ETF 万二+千一滑点，国债期货 3元/手+万五滑点）
BENCHMARK_CODE = '000300.XSHG'
ETF_COMMISSION_RATE = 0.0002
ETF_MIN_COMMISSION = 5.0
ETF_SLIPPAGE_RATE = 0.001

FUT_COMMISSION_RATE = 0.000003
FUT_MIN_COMMISSION = 3.0
FUT_SLIPPAGE_RATE = 0.0005

VERBOSE_LOG = True


# ==============================================================================
# 聚宽生命周期初始化
# ==============================================================================

def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_option('futures_margin_rate', FUTURES_MARGIN_RATE)
    log.set_level('order', 'error')

    # 双子账户：pindex=0 股票/ETF现货，pindex=1 中金所金融期货（国债期货）
    total_cash = context.portfolio.starting_cash
    stock_cash = total_cash * INIT_STOCK_CASH_RATIO
    futures_cash = total_cash - stock_cash
    set_subportfolios([
        SubPortfolioConfig(cash=stock_cash, type='stock'),
        SubPortfolioConfig(cash=futures_cash, type='index_futures'),
    ])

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

    total_rb = _py_sum(cfg['risk_budget'] for cfg in SPOT_RISK_ALLOCATION.values()) + BOND_RISK_BUDGET
    if abs(total_rb - 1.0) > 1e-6:
        raise ValueError('风险预算之和必须为 1.0，当前为: %.6f' % total_rb)

    # 组合模式
    g.overlay_mode = OVERLAY_MODE

    # 冰点宽度状态机变量
    g.state = 'DEFENSE'
    g.prev_breadth = None
    g.panic_min_breadth = 1.0
    g.cooldown_left = 0
    g.close_rows = []
    g.cached_all_active = []
    g.cached_non_st = []
    g.universe_age = 0
    g.target_action = 'HOLD'
    g.signal_reason = ''

    # 进攻波段跟踪变量（同时跟踪进攻标的自身净值/价格，保证两种模式下退出信号严格一致）
    g.entry_date = None
    g.entry_total_value = None
    g.entry_offense_price = None
    g.peak_offense_price = None
    g.entry_breadth = None
    g.hold_days = 0
    g.confirmed_reversal = False
    g.reclaimed_ma10 = False
    g.reclaimed_ma20 = False
    g.trade_records = []

    # 全天候 v5 变量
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
    g.initialized_aw = False

    # T+1 跨账户现金结算补扫标志
    g.pending_aw_rebalance = False
    g.pending_offense_sweep = False
    g.monthly_rebalance_due = False

    # 调度注册（严格按优先级顺序执行）
    run_daily(before_open_calc, time='before_open', reference_security=BENCHMARK_CODE)
    run_monthly(mark_monthly_rebalance_due, monthday=REBALANCE_MONTHDAY, time='before_open', reference_security=BENCHMARK_CODE)
    run_daily(on_market_open, time='open', reference_security=BENCHMARK_CODE)
    run_daily(record_exposures, time='after_close', reference_security=BENCHMARK_CODE)


# ==============================================================================
# 工具函数：全市场宽度计算（冰点宽度 v2）
# ==============================================================================

def _get_alla_universe(end_date):
    """获取截至 end_date 的全市场非 ST、上市满 60 日股票池（带 5 日滚动缓存）。"""
    if (not g.cached_all_active) or (g.universe_age % UNIVERSE_REFRESH_DAYS == 0):
        df_sec = get_all_securities('stock', date=end_date)
        if df_sec is None or df_sec.empty:
            return [], []

        all_active = [c for c in df_sec.index if c.endswith('.XSHG') or c.endswith('.XSHE')]
        if not all_active:
            return [], []

        end_ts = pd.Timestamp(end_date)
        start_ts = pd.to_datetime(df_sec.loc[all_active, 'start_date'])
        listed_mask = (end_ts - start_ts).dt.days > MIN_LISTED_DAYS
        eligible = [c for c, ok in zip(all_active, listed_mask.tolist()) if ok]
        if not eligible:
            g.cached_all_active = all_active
            g.cached_non_st = []
        else:
            st_df = get_extras('is_st', eligible, end_date=end_date, count=1)
            if st_df is None or st_df.empty:
                non_st = eligible
            else:
                is_st_ser = st_df.iloc[-1].fillna(True).astype(bool)
                non_st = is_st_ser[~is_st_ser].index.tolist()
            g.cached_all_active = all_active
            g.cached_non_st = non_st

    g.universe_age += 1
    return g.cached_all_active, g.cached_non_st


def calc_market_breadth(end_date):
    """基于后复权（fq='post'）20日滚动窗口增量计算全A市场宽度，严格无未来函数。"""
    all_active, non_st_codes = _get_alla_universe(end_date)
    if not all_active or not non_st_codes:
        return None, None, 0

    if len(g.close_rows) == 0:
        bars_needed = BREADTH_MA_WINDOW + 1
        df = get_price(
            all_active,
            end_date=end_date,
            count=bars_needed,
            frequency='daily',
            fields=['close', 'paused'],
            fq='post',
            panel=False,
        )
        if df is None or df.empty:
            return None, None, 0

        close_pivot = df.pivot(index='time', columns='code', values='close')
        paused_pivot = df.pivot(index='time', columns='code', values='paused')
        if len(close_pivot) < bars_needed:
            return None, None, 0

        for i in range(len(close_pivot)):
            g.close_rows.append(close_pivot.iloc[i])
        while len(g.close_rows) > BREADTH_MA_WINDOW:
            g.close_rows.pop(0)

        cols = [c for c in non_st_codes if c in close_pivot.columns]
        if not cols:
            return None, None, 0

        c_today_win = close_pivot.iloc[-BREADTH_MA_WINDOW:][cols]
        p_today = paused_pivot.iloc[-1][cols]
        valid_today = (p_today == 0) & c_today_win.notna().all(axis=0)
        n_today = int(valid_today.sum())
        if n_today == 0:
            return None, None, 0

        ma20_today = c_today_win.loc[:, valid_today].mean(axis=0)
        close_today = c_today_win.iloc[-1].loc[valid_today]
        breadth_today = float((close_today > ma20_today).sum()) / n_today

        c_prev_win = close_pivot.iloc[-(BREADTH_MA_WINDOW + 1):-1][cols]
        p_prev = paused_pivot.iloc[-2][cols]
        valid_prev = (p_prev == 0) & c_prev_win.notna().all(axis=0)
        n_prev = int(valid_prev.sum())
        if n_prev == 0:
            breadth_prev = breadth_today
        else:
            ma20_prev = c_prev_win.loc[:, valid_prev].mean(axis=0)
            close_prev = c_prev_win.iloc[-1].loc[valid_prev]
            breadth_prev = float((close_prev > ma20_prev).sum()) / n_prev

        return breadth_today, breadth_prev, n_today

    df = get_price(
        all_active,
        end_date=end_date,
        count=1,
        frequency='daily',
        fields=['close', 'paused'],
        fq='post',
        panel=False,
    )
    if df is None or df.empty:
        return None, None, 0

    day_df = df.set_index('code')
    day_close = day_df['close']
    day_paused = day_df['paused']

    g.close_rows.append(day_close)
    while len(g.close_rows) > BREADTH_MA_WINDOW:
        g.close_rows.pop(0)

    if len(g.close_rows) < BREADTH_MA_WINDOW:
        return None, None, 0

    close_win = pd.DataFrame(g.close_rows)
    cols = [c for c in non_st_codes if c in close_win.columns and c in day_paused.index]
    if not cols:
        return None, None, 0

    c_today_win = close_win[cols]
    p_today = day_paused.reindex(cols)
    valid_today = (p_today == 0) & c_today_win.notna().all(axis=0)
    n_today = int(valid_today.sum())
    if n_today == 0:
        return None, None, 0

    ma20_today = c_today_win.loc[:, valid_today].mean(axis=0)
    close_today = c_today_win.iloc[-1].loc[valid_today]
    breadth_today = float((close_today > ma20_today).sum()) / n_today
    breadth_prev = g.prev_breadth if g.prev_breadth is not None else breadth_today

    return breadth_today, breadth_prev, n_today


def check_offensive_above_ma(etf_list, window):
    """检查进攻 ETF 组合截至昨日收盘是否位于 window 日均线上方。"""
    above_count = 0
    valid_count = 0
    for code in etf_list:
        hist = attribute_history(code, window, '1d', ['close'], skip_paused=True, df=True, fq='pre')
        if hist is None or len(hist) < window:
            continue
        ma_val = float(hist['close'].mean())
        last_close = float(hist['close'].iloc[-1])
        valid_count += 1
        if last_close > ma_val:
            above_count += 1
    if valid_count == 0:
        return False
    return above_count > 0


def get_offensive_prev_close():
    """获取进攻标的昨日收盘价（用于精确计算进攻仓位自身的高点回撤，不受国债期货损益干扰）。"""
    code = OFFENSIVE_ETFS[0]
    hist = attribute_history(code, 1, '1d', ['close'], skip_paused=True, df=True, fq='pre')
    if hist is None or hist.empty:
        return None
    val = float(hist['close'].iloc[-1])
    return val if (math.isfinite(val) and val > 0) else None


# ==============================================================================
# 工具函数：全天候 v5（标的检查、协方差 ERC 求解、国债期货手数与移仓）
# ==============================================================================

def future_cont_code(symbol):
    return '%s9999.CCFX' % symbol


def extract_future_symbol(contract_code):
    m = re.match(r'^([A-Z]+)', contract_code)
    return m.group(1) if m else ''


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
    if data.paused:
        return False
    if data.last_price is None or math.isnan(data.last_price) or data.last_price <= 0:
        return False
    return True


def fetch_return_series(codes, end_date, lookback_days):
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
                valid_idx = np.where(np.isfinite(arr))[0]
                if len(valid_idx) > 0:
                    bad = valid_idx[np.abs(arr[valid_idx]) > 0.04]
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


def compute_erc_weights(context, current_data):
    today_str = context.current_dt.strftime('%Y-%m-%d')

    spot_candidates = []
    for cfg in g.spot_risk_allocation.values():
        for c in cfg['etfs']:
            if is_listed_etf(c, context.current_dt):
                spot_candidates.append(c)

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
        tot_err = abs(tot_act - total_tgt_bond)
        per_err = _py_sum(abs(cand[s] * unit_notional[s] - target_notional[s]) for s in valid_syms)
        loss = tot_err * 2.0 + per_err
        if loss < best_loss:
            best_loss = loss
            best_cand = cand

    return {dom_map[s]: best_cand[s] for s in valid_syms}


def roll_futures_if_needed(context, current_data):
    """检查期货子账户持仓：若主力合约已切换，则平旧开新保持手数不变。"""
    fut_positions = context.subportfolios[1].long_positions
    if not fut_positions:
        return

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
            order_target(held_code, 0, side='long', pindex=1)
            order_target(dom, lots, side='long', pindex=1)
            if g.verbose:
                log.info('[%s] 国债期货换月移仓: %s -> %s (%d 手)' % (
                    context.current_dt.strftime('%Y-%m-%d'), held_code, dom, lots
                ))


def execute_all_weather_rebalance(context, current_data, force_full=False):
    """
    执行全天候 v5 双账户再平衡。
    若因股票刚卖出资金 T+1 结算导致期货子账户现金暂未划足，
    返回 False 以便次日开盘自动补划并补齐目标仓位。
    """
    spot_w, bond_fut_w = compute_erc_weights(context, current_data)
    if not spot_w and not bond_fut_w:
        log.warn('[%s] 全天候无可配置标的，跳过再平衡' % context.current_dt.strftime('%Y-%m-%d'))
        return True

    total_value = context.portfolio.total_value
    stock_sub = context.subportfolios[0]
    fut_sub = context.subportfolios[1]

    raw_spot_ratio = _py_sum(spot_w.values()) * g.target_leverage
    spot_scale = g.target_leverage
    if raw_spot_ratio > g.max_spot_value_ratio and raw_spot_ratio > 0:
        spot_scale = g.max_spot_value_ratio / _py_sum(spot_w.values())

    spot_target_values = {
        code: total_value * spot_scale * w
        for code, w in spot_w.items()
    }
    target_fut_lots = allocate_bond_future_lots(
        bond_fut_w, total_value, g.target_leverage, context.current_dt, current_data
    )

    # 1. 期货子账户先平掉非目标合约或减仓
    for held_code in list(fut_sub.long_positions.keys()):
        cur_lots = fut_sub.long_positions[held_code].total_amount
        tgt_lots = target_fut_lots.get(held_code, 0)
        if cur_lots > tgt_lots:
            order_target(held_code, tgt_lots, side='long', pindex=1)

    # 2. 现货子账户清仓非目标标的（含残留的 512100），卖出超配现货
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
        if (not force_full) and g.initialized_aw and (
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

    # 3. 两子账户间划转现金（兼容 T+1 可转出资金限制）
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
    fut_cash_shortfall = False

    if need_to_fut > 1000.0:
        stock_xfer_cap = getattr(context.subportfolios[0], 'transferable_cash', context.subportfolios[0].available_cash)
        xfer = min(need_to_fut, max(0.0, stock_xfer_cap - 1000.0))
        if xfer > 1000.0:
            transfer_cash(0, 1, xfer)
        if (need_to_fut - xfer) > 5000.0:
            fut_cash_shortfall = True
    elif need_to_fut < -1000.0:
        fut_xfer_cap = getattr(context.subportfolios[1], 'transferable_cash', context.subportfolios[1].available_cash)
        xfer = min(-need_to_fut, max(0.0, fut_xfer_cap - est_margin * 2.5))
        if xfer > 1000.0:
            transfer_cash(1, 0, xfer)

    # 4. 期货子账户执行加仓/开仓（若现金暂时不足，按可用保证金能开多少先开多少，剩余次日补齐）
    for dom_code, tgt_lots in sorted(target_fut_lots.items()):
        cur_lots = (
            context.subportfolios[1].long_positions[dom_code].total_amount
            if dom_code in context.subportfolios[1].long_positions else 0
        )
        if tgt_lots > cur_lots:
            price = current_data[dom_code].last_price
            sym = extract_future_symbol(dom_code)
            unit_margin = price * BOND_FUTURE_MULTIPLIER * BOND_FUTURE_EST_MARGIN.get(sym, 0.04) * 1.15
            avail_fut_cash = context.subportfolios[1].available_cash
            max_add = int(avail_fut_cash // unit_margin) if unit_margin > 0 else 0
            actual_tgt = min(tgt_lots, cur_lots + max_add)
            if actual_tgt > cur_lots:
                order_target(dom_code, actual_tgt, side='long', pindex=1)
            if actual_tgt < tgt_lots:
                fut_cash_shortfall = True

    # 5. 现货子账户买入（注意为次日待划转的期货保证金预留现金，避免次日无法划出）
    reserve_for_fut = max(0.0, desired_fut_equity - context.subportfolios[1].total_value)
    spot_buys.sort(key=lambda x: x[2], reverse=True)
    for code, tgt_val, _ in spot_buys:
        data = current_data[code]
        if data.last_price >= data.high_limit:
            continue
        cur_val = context.subportfolios[0].positions[code].value if code in context.subportfolios[0].positions else 0.0
        usable_cash = max(0.0, context.subportfolios[0].available_cash - reserve_for_fut)
        if usable_cash < data.last_price * 100.0:
            continue
        capped_tgt = min(tgt_val, cur_val + usable_cash)
        if capped_tgt - cur_val >= data.last_price * 100.0:
            order_target_value(code, capped_tgt, pindex=0)

    g.initialized_aw = True

    if g.verbose:
        spot_str = ', '.join([
            '%s:%.1f%%' % (c[:6], v / total_value * 100.0)
            for c, v in sorted(spot_target_values.items())
        ])
        fut_str = ', '.join([
            '%s:%d手' % (d.split('.')[0], lots)
            for d, lots in sorted(target_fut_lots.items())
        ])
        log.info('[%s] 全天候v5再平衡%s | 总净值:%.0f | 现货:%s | 国债期货:%s' % (
            context.current_dt.strftime('%Y-%m-%d'),
            '(待T+1补划期货)' if fut_cash_shortfall else '',
            total_value,
            spot_str,
            fut_str,
        ))

    return not fut_cash_shortfall


# ==============================================================================
# 核心每日调度：冰点宽度信号优先 -> 持仓状态机执行 -> 全天候底座托管
# ==============================================================================

def mark_monthly_rebalance_due(context):
    """每月首个交易日盘前标记全天候月度再平衡待执行（若处于进攻态则自动延后/跳过）。"""
    g.monthly_rebalance_due = True


def before_open_calc(context):
    """盘前计算全市场宽度并驱动冰点宽度高优先级状态机。"""
    prev_date = context.previous_date
    breadth_today, breadth_prev, n_valid = calc_market_breadth(prev_date)

    g.target_action = 'HOLD'
    g.signal_reason = ''

    if breadth_today is None:
        return

    if g.cooldown_left > 0:
        g.cooldown_left -= 1

    record(breadth_pct=round(breadth_today * 100.0, 2))

    if g.state == 'DEFENSE':
        if g.cooldown_left == 0 and breadth_today < BREADTH_ENTRY_LOW:
            g.state = 'ARMED'
            g.panic_min_breadth = breadth_today
            log.info(
                '[%s] 触发冰点警戒(ARMED): Breadth_20=%.2f%% (< %.0f%%), 有效股票=%d',
                prev_date, breadth_today * 100, BREADTH_ENTRY_LOW * 100, n_valid
            )

    elif g.state == 'ARMED':
        if breadth_today < g.panic_min_breadth:
            g.panic_min_breadth = breadth_today

        rebound_up = (breadth_today - breadth_prev) >= MIN_REBOUND_STEP
        reclaim_level = breadth_today >= BREADTH_RECLAIM

        if rebound_up or reclaim_level:
            g.target_action = 'ENTER_OFFENSE'
            g.signal_reason = (
                '冰点右侧拐头(低点%.2f%% -> 前日%.2f%% -> 昨日%.2f%%)'
                % (g.panic_min_breadth * 100, breadth_prev * 100, breadth_today * 100)
            )
            g.entry_breadth = breadth_today

    elif g.state == 'OFFENSE':
        g.hold_days += 1
        off_price = get_offensive_prev_close()
        if off_price is not None:
            if g.peak_offense_price is None or off_price > g.peak_offense_price:
                g.peak_offense_price = off_price
            drawdown_from_peak = (
                (g.peak_offense_price - off_price) / g.peak_offense_price
                if g.peak_offense_price > 0 else 0.0
            )
        else:
            drawdown_from_peak = 0.0

        above_ma10 = check_offensive_above_ma(OFFENSIVE_ETFS, STAGE1_MA_WINDOW)
        above_ma20 = check_offensive_above_ma(OFFENSIVE_ETFS, STAGE2_MA_WINDOW)
        if above_ma10:
            g.reclaimed_ma10 = True
        if above_ma20:
            g.reclaimed_ma20 = True

        if (not g.confirmed_reversal) and (breadth_today >= BREADTH_CONFIRM_REVERSAL):
            g.confirmed_reversal = True
            log.info(
                '[%s] 宽度突破%.0f%%(%.2f%%), 确认反转, 切换至Stage2(MA%d + %.0f%%回撤)',
                prev_date,
                BREADTH_CONFIRM_REVERSAL * 100,
                breadth_today * 100,
                STAGE2_MA_WINDOW,
                TRAILING_STOP_PCT * 100,
            )

        stage_label = 'Stage2' if g.confirmed_reversal else 'Stage1'
        if drawdown_from_peak >= TRAILING_STOP_PCT:
            g.target_action = 'EXIT_TO_DEFENSE'
            g.signal_reason = '%s跟踪回撤止盈/止损(高点回撤%.2f%% >= %.0f%%)' % (
                stage_label, drawdown_from_peak * 100, TRAILING_STOP_PCT * 100
            )
        elif (not g.confirmed_reversal) and g.reclaimed_ma10 and (not above_ma10):
            g.target_action = 'EXIT_TO_DEFENSE'
            g.signal_reason = 'Stage1跌破MA%d跟踪止盈线(Breadth_20=%.2f%%)' % (
                STAGE1_MA_WINDOW, breadth_today * 100
            )
        elif g.confirmed_reversal and g.reclaimed_ma20 and (not above_ma20):
            g.target_action = 'EXIT_TO_DEFENSE'
            g.signal_reason = 'Stage2跌破MA%d趋势止盈(Breadth_20=%.2f%%)' % (
                STAGE2_MA_WINDOW, breadth_today * 100
            )

    g.prev_breadth = breadth_today


def _enter_offense_positions(context, current_data):
    """执行高优先级冰点进攻建仓：抢占全天候仓位，买入中证1000 ETF。"""
    stock_sub = context.subportfolios[0]
    fut_sub = context.subportfolios[1]

    # 1. EXCLUSIVE 模式下先清仓全部国债期货；SPOT_OVERRIDE 模式下保留国债期货
    if g.overlay_mode == 'EXCLUSIVE':
        for held_code in list(fut_sub.long_positions.keys()):
            if fut_sub.long_positions[held_code].total_amount > 0:
                order_target(held_code, 0, side='long', pindex=1)

    # 2. 清仓全天候现货 ETF（保留非冲突的进攻标的）
    for code in list(stock_sub.positions.keys()):
        if code not in OFFENSIVE_ETFS and stock_sub.positions[code].total_amount > 0:
            if not current_data[code].paused:
                order_target_value(code, 0, pindex=0)

    # 3. EXCLUSIVE 模式下将期货子账户全部可转出资金划回现货子账户
    g.pending_offense_sweep = False
    if g.overlay_mode == 'EXCLUSIVE':
        fut_xfer_cap = getattr(context.subportfolios[1], 'transferable_cash', context.subportfolios[1].available_cash)
        if fut_xfer_cap > 1000.0:
            transfer_cash(1, 0, fut_xfer_cap)
        # 若仍有平仓保证金待 T+1 结算，标记次日开盘补扫
        if context.subportfolios[1].total_value > 5000.0:
            g.pending_offense_sweep = True

    # 4. 买入进攻标的（中证1000 ETF）
    tradable = [
        c for c in OFFENSIVE_ETFS
        if (not current_data[c].paused) and (current_data[c].last_price > 0)
    ]
    if tradable:
        avail_val = context.subportfolios[0].total_value * (1.0 - CASH_BUFFER_RATIO)
        per_val = avail_val / len(tradable)
        for c in tradable:
            order_target_value(c, per_val, pindex=0)

        g.state = 'OFFENSE'
        g.entry_date = context.current_dt.date()
        g.entry_total_value = context.portfolio.total_value
        g.entry_offense_price = float(current_data[tradable[0]].last_price)
        g.peak_offense_price = g.entry_offense_price
        g.hold_days = 0
        g.confirmed_reversal = False
        g.reclaimed_ma10 = False
        g.reclaimed_ma20 = False
        g.pending_aw_rebalance = False
        g.monthly_rebalance_due = False
        log.info(
            '[%s] 冰点优先进攻(%s | 模式=%s): 投入现货=%.0f/%.0f, %s',
            g.entry_date, ','.join(tradable), g.overlay_mode,
            avail_val, context.portfolio.total_value, g.signal_reason
        )


def _sweep_remaining_cash_to_offense(context, current_data):
    """EXCLUSIVE 模式下，T+1 将期货账户结算释放的剩余现金补划并补买中证1000 ETF。"""
    if g.overlay_mode != 'EXCLUSIVE' or g.state != 'OFFENSE':
        g.pending_offense_sweep = False
        return

    fut_xfer_cap = getattr(context.subportfolios[1], 'transferable_cash', context.subportfolios[1].available_cash)
    if fut_xfer_cap > 1000.0:
        transfer_cash(1, 0, fut_xfer_cap)

    tradable = [
        c for c in OFFENSIVE_ETFS
        if (not current_data[c].paused) and (current_data[c].last_price > 0)
    ]
    if tradable and context.subportfolios[0].available_cash > max(MIN_TRADE_VALUE, context.portfolio.total_value * 0.01):
        avail_val = context.subportfolios[0].total_value * (1.0 - CASH_BUFFER_RATIO)
        per_val = avail_val / len(tradable)
        for c in tradable:
            order_target_value(c, per_val, pindex=0)

    g.pending_offense_sweep = (context.subportfolios[1].total_value > 5000.0)


def _exit_offense_to_all_weather(context, current_data):
    """退出冰点进攻，清仓中证1000 ETF 并立即切回全天候 v5 底座。"""
    cur_date = context.current_dt.date()
    stock_sub = context.subportfolios[0]

    for c in list(stock_sub.positions.keys()):
        if c in OFFENSIVE_ETFS and stock_sub.positions[c].total_amount > 0:
            if not current_data[c].paused:
                order_target_value(c, 0, pindex=0)

    port_ret_pct = (
        (context.portfolio.total_value / g.entry_total_value - 1.0) * 100.0
        if g.entry_total_value and g.entry_total_value > 0 else 0.0
    )
    etf_price = float(current_data[OFFENSIVE_ETFS[0]].last_price)
    etf_ret_pct = (
        (etf_price / g.entry_offense_price - 1.0) * 100.0
        if g.entry_offense_price and g.entry_offense_price > 0 else 0.0
    )
    g.trade_records.append({
        'entry_date': str(g.entry_date),
        'exit_date': str(cur_date),
        'hold_days': g.hold_days,
        'port_ret_pct': round(port_ret_pct, 2),
        'etf_ret_pct': round(etf_ret_pct, 2),
        'reason': g.signal_reason,
    })
    log.info(
        '[%s] 退出冰点进攻切回全天候v5: 持仓%d天, 组合期间%+.2f%% (1000ETF %+.2f%%), 原因=%s',
        cur_date, g.hold_days, port_ret_pct, etf_ret_pct, g.signal_reason
    )

    g.state = 'DEFENSE'
    g.cooldown_left = COOLDOWN_DAYS
    g.panic_min_breadth = 1.0
    g.entry_date = None
    g.entry_total_value = None
    g.entry_offense_price = None
    g.peak_offense_price = None
    g.hold_days = 0
    g.confirmed_reversal = False
    g.reclaimed_ma10 = False
    g.reclaimed_ma20 = False
    g.pending_offense_sweep = False
    g.monthly_rebalance_due = False

    # 立即重建全天候 v5（若资金 T+1 未划足则次日自动补齐）
    done = execute_all_weather_rebalance(context, current_data, force_full=True)
    g.pending_aw_rebalance = not done


def on_market_open(context):
    """每日开盘主入口：冰点宽度信号第一优先级，全天候底座第二优先级。"""
    current_data = get_current_data()

    # 优先级 1：冰点宽度入场/离场切换信号
    if g.target_action == 'ENTER_OFFENSE':
        _enter_offense_positions(context, current_data)
        return

    if g.target_action == 'EXIT_TO_DEFENSE':
        _exit_offense_to_all_weather(context, current_data)
        return

    # 优先级 2：若当前处于冰点进攻持仓态，保护进攻仓位不被全天候再平衡干扰
    if g.state == 'OFFENSE':
        if g.pending_offense_sweep:
            _sweep_remaining_cash_to_offense(context, current_data)
        if g.overlay_mode == 'SPOT_OVERRIDE':
            # SPOT_OVERRIDE 模式下保留的国债期货仍需正常换月移仓
            roll_futures_if_needed(context, current_data)
        return

    # 优先级 3：防守/警戒态（DEFENSE / ARMED）—— 全权运行达利欧全天候 v5
    roll_futures_if_needed(context, current_data)

    if (not g.initialized_aw) or g.pending_aw_rebalance or g.monthly_rebalance_due:
        force_full = (not g.initialized_aw) or g.pending_aw_rebalance
        done = execute_all_weather_rebalance(context, current_data, force_full=force_full)
        g.pending_aw_rebalance = not done
        g.monthly_rebalance_due = False


# ==============================================================================
# 监控记录与回测结束汇总
# ==============================================================================

def record_exposures(context):
    """收盘后记录各资产敞口及当前状态（0=全天候底座, 100=冰点进攻）。"""
    total_value = context.portfolio.total_value
    if total_value <= 0:
        return

    stock_pos = context.subportfolios[0].positions
    fut_pos = context.subportfolios[1].long_positions

    offense_val = _py_sum(stock_pos[c].value for c in OFFENSIVE_ETFS if c in stock_pos)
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
        offense_pct=round(offense_val / total_value * 100.0, 2),
        aw_spot_pct=round((equity_val + gold_val + comm_val) / total_value * 100.0, 2),
        bond_fut_pct=round(bond_notional / total_value * 100.0, 2),
    )


def on_strategy_end(context):
    """回测结束输出冰点进攻波段台账汇总。"""
    n = len(g.trade_records)
    if n == 0:
        log.info('=== 回测结束：未触发完整冰点进攻波段 ===')
        return
    port_rets = [r['port_ret_pct'] for r in g.trade_records]
    wins = [r for r in port_rets if r > 0]
    win_rate = len(wins) / float(n) * 100.0
    avg_ret = float(np.mean(port_rets))
    avg_days = float(np.mean([r['hold_days'] for r in g.trade_records]))
    log.info(
        '=== 冰点进攻波段汇总(模式=%s): 共%d笔, 胜率%.1f%%, 笔均组合收益%+.2f%%, 平均持仓%.1f天 ===',
        g.overlay_mode, n, win_rate, avg_ret, avg_days
    )
    for idx, rec in enumerate(g.trade_records, 1):
        log.info(
            '  #%02d %s -> %s (%2d天) 组合%+6.2f%% (1000ETF %+6.2f%%) | %s',
            idx, rec['entry_date'], rec['exit_date'], rec['hold_days'],
            rec['port_ret_pct'], rec['etf_ret_pct'], rec['reason']
        )
