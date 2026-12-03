# -*- coding: utf-8 -*-
"""
A股全市场「冰点宽度（Market Breadth）」抄底策略（聚宽 14:50 尾盘止盈止损版）

改造要点（与日频定稿版完全相同参数，仅升级退出执行时机）：
1. 入场逻辑不变：盘前基于 T-1 全市场 A 股宽度 Breadth_20 (< 11% 警戒 -> 拐头/站回 14%)，
   次日 09:30 开盘清仓国债 ETF，买入中证1000 ETF（512100.XSHG）。
2. 退出逻辑升级为「14:50 尾盘实时检查 + 当日执行」（需聚宽分钟频回测）：
   - 严格遵守 A 股股票 ETF T+1 制度（买入当日仅更新高点与均线状态，次日起每日 14:50 检查退出）；
   - 14:50 使用实时现价计算当日实时 MA10 / MA20 及实时总资产峰值回撤；
   - 一旦触发 5% 峰值回撤、Stage 1 跌破 MA10 或 Stage 2 跌破 MA20，于当日 14:50 立即清仓中证1000 ETF
     并当场买回国债 ETF（511260.XSHG），彻底消除次日开盘前的隔夜低开跳空风险。
"""

from jqdata import *
import datetime
import numpy as np
import pandas as pd


# ==============================================================================
# 策略参数配置区（与日频定稿版 100% 一致）
# ==============================================================================

UNIVERSE = 'ALL_A'
MIN_LISTED_DAYS = 60
UNIVERSE_REFRESH_DAYS = 5
BREADTH_MA_WINDOW = 20

OFFENSIVE_ETFS = [
    '512100.XSHG',
]
PRIMARY_DEFENSIVE_ETF = '511260.XSHG'
FALLBACK_DEFENSIVE_ETF = '511010.XSHG'
ALL_DEFENSIVE_CANDIDATES = (PRIMARY_DEFENSIVE_ETF, FALLBACK_DEFENSIVE_ETF)
DEFENSIVE_10Y_START_DATE = datetime.date(2017, 8, 28)

BREADTH_ENTRY_LOW = 0.11
BREADTH_RECLAIM = 0.14
MIN_REBOUND_STEP = 0.005
COOLDOWN_DAYS = 3

BREADTH_CONFIRM_REVERSAL = 0.55
STAGE1_MA_WINDOW = 10
STAGE2_MA_WINDOW = 20
TRAILING_STOP_PCT = 0.05

BENCHMARK_CODE = '000300.XSHG'
CASH_BUFFER_RATIO = 0.003
MIN_TRADE_VALUE = 2000.0
COMMISSION_RATE = 0.0002
MIN_COMMISSION = 5.0
SLIPPAGE_RATE = 0.0005


# ==============================================================================
# 聚宽生命周期函数
# ==============================================================================

def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)

    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0,
            open_commission=COMMISSION_RATE,
            close_commission=COMMISSION_RATE,
            close_today_commission=0,
            min_commission=MIN_COMMISSION,
        ),
        type='fund',
    )
    set_slippage(PriceRelatedSlippage(SLIPPAGE_RATE), type='fund')
    log.set_level('order', 'error')

    g.state = 'DEFENSE'
    g.prev_breadth = None
    g.panic_min_breadth = 1.0
    g.cooldown_left = 0
    g.close_rows = []
    g.cached_all_active = []
    g.cached_non_st = []
    g.universe_age = 0

    g.entry_date = None
    g.entry_value = None
    g.entry_breadth = None
    g.peak_value = None
    g.hold_days = 0
    g.confirmed_reversal = False
    g.reclaimed_ma10 = False
    g.reclaimed_ma20 = False
    g.last_breadth = None

    g.trade_records = []

    run_daily(before_open_calc, time='before_open')
    run_daily(on_market_open, time='open')
    run_daily(on_tail_exit_check, time='14:50')


def get_defensive_etf(ref_date):
    if ref_date >= DEFENSIVE_10Y_START_DATE:
        return PRIMARY_DEFENSIVE_ETF
    return FALLBACK_DEFENSIVE_ETF


def _get_alla_universe(end_date):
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


def check_offensive_above_ma_intraday(etf_list, window, current_data):
    """使用前 (window - 1) 个交易日收盘价 + 当日 14:50 实时现价计算当日实时 MA 并判断站上情况。"""
    above_count = 0
    valid_count = 0
    prev_bars = window - 1
    for code in etf_list:
        cur_price = current_data[code].last_price
        if (cur_price is None) or (cur_price <= 0) or np.isnan(cur_price):
            continue
        hist = attribute_history(code, prev_bars, '1d', ['close'], skip_paused=True, df=True, fq='pre')
        if hist is None or len(hist) < prev_bars:
            continue
        ma_val = (float(hist['close'].sum()) + float(cur_price)) / float(window)
        valid_count += 1
        if float(cur_price) > ma_val:
            above_count += 1
    if valid_count == 0:
        return False
    return above_count > 0


def before_open_calc(context):
    """盘前计算全市场宽度：负责入场信号与 Stage 2 反转确认。"""
    prev_date = context.previous_date
    breadth_today, breadth_prev, n_valid = calc_market_breadth(prev_date)

    g.target_action = 'HOLD'
    g.signal_reason = ''

    if breadth_today is None:
        return

    g.last_breadth = breadth_today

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
        if (not g.confirmed_reversal) and (breadth_today >= BREADTH_CONFIRM_REVERSAL):
            g.confirmed_reversal = True
            log.info(
                '[%s] 宽度突破%.0f%%(%.2f%%), 确认反转, 切换至Stage2(14:50 MA%d + %.0f%%回撤)',
                prev_date,
                BREADTH_CONFIRM_REVERSAL * 100,
                breadth_today * 100,
                STAGE2_MA_WINDOW,
                TRAILING_STOP_PCT * 100,
            )

    g.prev_breadth = breadth_today


def on_market_open(context):
    """开盘执行入场与防守底仓维护。"""
    current_data = get_current_data()
    cur_date = context.current_dt.date()
    def_etf = get_defensive_etf(cur_date)

    if g.target_action == 'ENTER_OFFENSE':
        for c in ALL_DEFENSIVE_CANDIDATES:
            if c in context.portfolio.positions:
                order_target_value(c, 0)

        tradable = [
            c for c in OFFENSIVE_ETFS
            if (not current_data[c].paused) and (current_data[c].last_price > 0)
        ]
        if tradable:
            avail_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
            per_val = avail_val / len(tradable)
            for c in tradable:
                order_target_value(c, per_val)

            g.state = 'OFFENSE'
            g.entry_date = cur_date
            g.entry_value = context.portfolio.total_value
            g.peak_value = g.entry_value
            g.hold_days = 0
            g.confirmed_reversal = False
            g.reclaimed_ma10 = False
            g.reclaimed_ma20 = False
            log.info('[%s] 09:30买入进攻组合(%s): %s', g.entry_date, ','.join(tradable), g.signal_reason)

    elif g.state in ('DEFENSE', 'ARMED'):
        def_ready = (not current_data[def_etf].paused) and (current_data[def_etf].last_price > 0)
        if def_ready:
            switched = False
            for c in ALL_DEFENSIVE_CANDIDATES:
                if c != def_etf and c in context.portfolio.positions and context.portfolio.positions[c].value > MIN_TRADE_VALUE:
                    order_target_value(c, 0)
                    switched = True

            target_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
            cur_val = (
                context.portfolio.positions[def_etf].value
                if def_etf in context.portfolio.positions else 0.0
            )
            if switched or abs(target_val - cur_val) > max(MIN_TRADE_VALUE, target_val * 0.03):
                order_target_value(def_etf, target_val)


def on_tail_exit_check(context):
    """每日 14:50 尾盘实时检查止盈止损并当日执行，消除隔夜跳空风险。"""
    if g.state != 'OFFENSE':
        return

    current_data = get_current_data()
    cur_date = context.current_dt.date()
    total_val = context.portfolio.total_value
    if g.peak_value is None or total_val > g.peak_value:
        g.peak_value = total_val

    above_ma10 = check_offensive_above_ma_intraday(OFFENSIVE_ETFS, STAGE1_MA_WINDOW, current_data)
    above_ma20 = check_offensive_above_ma_intraday(OFFENSIVE_ETFS, STAGE2_MA_WINDOW, current_data)
    if above_ma10:
        g.reclaimed_ma10 = True
    if above_ma20:
        g.reclaimed_ma20 = True

    # 严格遵守 A 股股票 ETF T+1：买入当日不可卖出，仅更新峰值与均线站上状态
    if g.entry_date is None or cur_date <= g.entry_date:
        return

    drawdown_from_peak = (g.peak_value - total_val) / g.peak_value if g.peak_value > 0 else 0.0
    stage_label = 'Stage2' if g.confirmed_reversal else 'Stage1'
    exit_reason = ''

    if drawdown_from_peak >= TRAILING_STOP_PCT:
        exit_reason = '%s尾盘14:50回撤止盈/止损(高点回撤%.2f%% >= %.0f%%)' % (
            stage_label, drawdown_from_peak * 100, TRAILING_STOP_PCT * 100
        )
    elif (not g.confirmed_reversal) and g.reclaimed_ma10 and (not above_ma10):
        exit_reason = 'Stage1尾盘14:50跌破MA%d(前日宽度=%.2f%%)' % (
            STAGE1_MA_WINDOW, (g.last_breadth or 0.0) * 100
        )
    elif g.confirmed_reversal and g.reclaimed_ma20 and (not above_ma20):
        exit_reason = 'Stage2尾盘14:50跌破MA%d(前日宽度=%.2f%%)' % (
            STAGE2_MA_WINDOW, (g.last_breadth or 0.0) * 100
        )

    if not exit_reason:
        return

    # 14:50 当场清仓进攻 ETF 并买回国债 ETF
    for c in list(context.portfolio.positions.keys()):
        if c in OFFENSIVE_ETFS:
            order_target_value(c, 0)

    def_etf = get_defensive_etf(cur_date)
    if (not current_data[def_etf].paused) and (current_data[def_etf].last_price > 0):
        target_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
        order_target_value(def_etf, target_val)

    ret_pct = (
        (context.portfolio.total_value / g.entry_value - 1.0) * 100.0
        if g.entry_value and g.entry_value > 0 else 0.0
    )
    g.trade_records.append({
        'entry_date': str(g.entry_date),
        'exit_date': str(cur_date),
        'hold_days': g.hold_days,
        'ret_pct': round(ret_pct, 2),
        'reason': exit_reason,
    })
    log.info(
        '[%s] 14:50清仓换回国债(%s): 持仓%d天, 单笔收益%+.2f%%, 原因=%s',
        cur_date, def_etf, g.hold_days, ret_pct, exit_reason
    )

    g.state = 'DEFENSE'
    g.cooldown_left = COOLDOWN_DAYS
    g.panic_min_breadth = 1.0
    g.entry_date = None
    g.entry_value = None
    g.peak_value = None
    g.hold_days = 0
    g.confirmed_reversal = False
    g.reclaimed_ma10 = False
    g.reclaimed_ma20 = False


def on_strategy_end(context):
    n = len(g.trade_records)
    if n == 0:
        log.info('=== 回测结束：未产生完整进攻波段交易 ===')
        return
    rets = [r['ret_pct'] for r in g.trade_records]
    wins = [r for r in rets if r > 0]
    win_rate = len(wins) / float(n) * 100.0
    avg_ret = float(np.mean(rets))
    avg_days = float(np.mean([r['hold_days'] for r in g.trade_records]))
    log.info(
        '=== 冰点宽度抄底交易汇总(14:50尾盘版): 共%d笔, 胜率%.1f%%, 笔均收益%+.2f%%, 平均持仓%.1f天 ===',
        n, win_rate, avg_ret, avg_days
    )
    for idx, rec in enumerate(g.trade_records, 1):
        log.info(
            '  #%02d %s -> %s (%2d天) %+6.2f%% | %s',
            idx, rec['entry_date'], rec['exit_date'], rec['hold_days'], rec['ret_pct'], rec['reason']
        )
