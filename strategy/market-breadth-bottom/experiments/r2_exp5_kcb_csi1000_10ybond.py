# -*- coding: utf-8 -*-
"""
R2 Exp 5: 高弹性进攻组合 (中证1000 512100 + 科创50 588000，2020-11前自动回退创业板 159915) + 10年国债ETF (511260，上市前自动回退 511010)。
- 信号与离场逻辑与 r2_exp3_alla_ma5_confirm.py 一致（ALL_A <12%, MA5确认, 两阶段MA10/6% -> MA20/7% + 80%过热）
"""

from jqdata import *
import numpy as np
import pandas as pd


# ==============================================================================
# 策略参数配置区
# ==============================================================================

UNIVERSE = 'ALL_A'
MIN_LISTED_DAYS = 60
BREADTH_MA_WINDOW = 20

PRIMARY_OFFENSIVE_ETFS = [
    '512100.XSHG',              # 中证1000ETF
    '588000.XSHG',              # 科创50ETF（2020-11-16上市）
]
FALLBACK_OFFENSIVE_ETFS = [
    '512100.XSHG',              # 中证1000ETF
    '159915.XSHE',              # 创业板ETF（2011-12-09上市）
]
ALL_OFFENSIVE_CANDIDATES = ('512100.XSHG', '588000.XSHG', '159915.XSHE')

PRIMARY_DEFENSIVE_ETF = '511260.XSHG'   # 10年期国债ETF（2017-08-24上市）
FALLBACK_DEFENSIVE_ETF = '511010.XSHG'  # 5年期国债ETF（2013-03-25上市）

BREADTH_ENTRY_LOW = 0.12
BREADTH_RECLAIM = 0.15
MIN_REBOUND_STEP = 0.005
ENTRY_CONFIRM_MA_WINDOW = 5
STALE_ARMED_RESET_BREADTH = 0.35
COOLDOWN_DAYS = 3

BREADTH_CONFIRM_REVERSAL = 0.55
BREADTH_EXIT_EXTREME = 0.80
STAGE1_MA_WINDOW = 10
STAGE1_TRAILING_STOP_PCT = 0.06
STAGE2_MA_WINDOW = 20
STAGE2_TRAILING_STOP_PCT = 0.07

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
    g.sec_start_cache = {}
    g.active_offensive_etfs = []

    g.entry_date = None
    g.entry_value = None
    g.entry_breadth = None
    g.peak_value = None
    g.hold_days = 0
    g.confirmed_reversal = False
    g.reclaimed_ma10 = False
    g.reclaimed_ma20 = False

    g.trade_records = []

    run_daily(before_open_calc, time='before_open')
    run_daily(on_market_open, time='open')


def _is_listed(code, ref_date, min_days=1):
    if code not in g.sec_start_cache:
        try:
            info = get_security_info(code)
            g.sec_start_cache[code] = info.start_date if info is not None else None
        except Exception:
            g.sec_start_cache[code] = None
    sd = g.sec_start_cache[code]
    if sd is None:
        return False
    return (ref_date - sd).days >= min_days


def get_offensive_etfs(ref_date):
    if _is_listed('588000.XSHG', ref_date, min_days=25):
        return list(PRIMARY_OFFENSIVE_ETFS)
    return list(FALLBACK_OFFENSIVE_ETFS)


def get_defensive_etf(ref_date):
    if _is_listed(PRIMARY_DEFENSIVE_ETF, ref_date, min_days=1):
        return PRIMARY_DEFENSIVE_ETF
    return FALLBACK_DEFENSIVE_ETF


def _get_alla_universe(end_date):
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
        return all_active, []

    st_df = get_extras('is_st', eligible, end_date=end_date, count=1)
    if st_df is None or st_df.empty:
        return all_active, eligible

    is_st_ser = st_df.iloc[-1].fillna(True).astype(bool)
    non_st = is_st_ser[~is_st_ser].index.tolist()
    return all_active, non_st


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


def check_offensive_above_ma(etf_list, window):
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


def before_open_calc(context):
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
        if breadth_today >= STALE_ARMED_RESET_BREADTH:
            g.state = 'DEFENSE'
            g.panic_min_breadth = 1.0
            log.info(
                '[%s] 警戒态超时重置(ARMED->DEFENSE): Breadth_20=%.2f%% >= %.0f%%',
                prev_date, breadth_today * 100, STALE_ARMED_RESET_BREADTH * 100
            )
        else:
            if breadth_today < g.panic_min_breadth:
                g.panic_min_breadth = breadth_today

            rebound_up = (breadth_today - breadth_prev) >= MIN_REBOUND_STEP
            reclaim_level = breadth_today >= BREADTH_RECLAIM
            candidate_etfs = get_offensive_etfs(prev_date)
            price_confirm = check_offensive_above_ma(candidate_etfs, ENTRY_CONFIRM_MA_WINDOW)

            if (rebound_up or reclaim_level) and price_confirm:
                g.target_action = 'ENTER_OFFENSE'
                g.active_offensive_etfs = candidate_etfs
                g.signal_reason = (
                    '冰点右侧拐头+MA%d确认(低点%.2f%% -> 前日%.2f%% -> 昨日%.2f%%)'
                    % (ENTRY_CONFIRM_MA_WINDOW, g.panic_min_breadth * 100, breadth_prev * 100, breadth_today * 100)
                )
                g.entry_breadth = breadth_today

    elif g.state == 'OFFENSE':
        g.hold_days += 1
        total_val = context.portfolio.total_value
        if g.peak_value is None or total_val > g.peak_value:
            g.peak_value = total_val

        active_etfs = g.active_offensive_etfs if g.active_offensive_etfs else get_offensive_etfs(prev_date)
        drawdown_from_peak = (g.peak_value - total_val) / g.peak_value if g.peak_value > 0 else 0.0
        above_ma10 = check_offensive_above_ma(active_etfs, STAGE1_MA_WINDOW)
        above_ma20 = check_offensive_above_ma(active_etfs, STAGE2_MA_WINDOW)
        if above_ma10:
            g.reclaimed_ma10 = True
        if above_ma20:
            g.reclaimed_ma20 = True

        if (not g.confirmed_reversal) and (breadth_today >= BREADTH_CONFIRM_REVERSAL):
            g.confirmed_reversal = True
            log.info(
                '[%s] 宽度突破%.0f%%(%.2f%%), 确认反转, 切换至Stage2(MA%d + %.0f%%回撤 + %.0f%%过热上限)',
                prev_date,
                BREADTH_CONFIRM_REVERSAL * 100,
                breadth_today * 100,
                STAGE2_MA_WINDOW,
                STAGE2_TRAILING_STOP_PCT * 100,
                BREADTH_EXIT_EXTREME * 100,
            )

        if not g.confirmed_reversal:
            if drawdown_from_peak >= STAGE1_TRAILING_STOP_PCT:
                g.target_action = 'EXIT_TO_DEFENSE'
                g.signal_reason = 'Stage1跟踪回撤止盈/止损(高点回撤%.2f%% >= %.0f%%)' % (
                    drawdown_from_peak * 100, STAGE1_TRAILING_STOP_PCT * 100
                )
            elif g.reclaimed_ma10 and (not above_ma10):
                g.target_action = 'EXIT_TO_DEFENSE'
                g.signal_reason = 'Stage1跌破MA%d跟踪止盈线(Breadth_20=%.2f%%)' % (
                    STAGE1_MA_WINDOW, breadth_today * 100
                )
        else:
            if breadth_today >= BREADTH_EXIT_EXTREME:
                g.target_action = 'EXIT_TO_DEFENSE'
                g.signal_reason = 'Stage2极端过热止盈(Breadth_20=%.2f%% >= %.0f%%)' % (
                    breadth_today * 100, BREADTH_EXIT_EXTREME * 100
                )
            elif drawdown_from_peak >= STAGE2_TRAILING_STOP_PCT:
                g.target_action = 'EXIT_TO_DEFENSE'
                g.signal_reason = 'Stage2跟踪回撤止盈(高点回撤%.2f%% >= %.0f%%)' % (
                    drawdown_from_peak * 100, STAGE2_TRAILING_STOP_PCT * 100
                )
            elif g.reclaimed_ma20 and (not above_ma20):
                g.target_action = 'EXIT_TO_DEFENSE'
                g.signal_reason = 'Stage2双ETF跌破MA%d趋势止盈(Breadth_20=%.2f%%)' % (
                    STAGE2_MA_WINDOW, breadth_today * 100
                )

    g.prev_breadth = breadth_today


def on_market_open(context):
    current_data = get_current_data()
    cur_date = context.current_dt.date()
    def_etf = get_defensive_etf(cur_date)

    if g.target_action == 'ENTER_OFFENSE':
        for c in (PRIMARY_DEFENSIVE_ETF, FALLBACK_DEFENSIVE_ETF):
            if c in context.portfolio.positions:
                order_target_value(c, 0)

        target_etfs = g.active_offensive_etfs if g.active_offensive_etfs else get_offensive_etfs(cur_date)
        tradable = [
            c for c in target_etfs
            if (not current_data[c].paused) and (current_data[c].last_price > 0)
        ]
        if tradable:
            avail_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
            per_val = avail_val / len(tradable)
            for c in tradable:
                order_target_value(c, per_val)

            g.state = 'OFFENSE'
            g.active_offensive_etfs = tradable
            g.entry_date = cur_date
            g.entry_value = context.portfolio.total_value
            g.peak_value = g.entry_value
            g.hold_days = 0
            g.confirmed_reversal = False
            g.reclaimed_ma10 = False
            g.reclaimed_ma20 = False
            log.info('[%s] 买入进攻组合(%s): %s', g.entry_date, ','.join(tradable), g.signal_reason)

    elif g.target_action == 'EXIT_TO_DEFENSE':
        for c in list(context.portfolio.positions.keys()):
            if c in ALL_OFFENSIVE_CANDIDATES:
                order_target_value(c, 0)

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
            'reason': g.signal_reason,
        })
        log.info(
            '[%s] 清仓换回国债(%s): 持仓%d天, 单笔收益%+.2f%%, 原因=%s',
            cur_date, def_etf, g.hold_days, ret_pct, g.signal_reason
        )

        g.state = 'DEFENSE'
        g.cooldown_left = COOLDOWN_DAYS
        g.panic_min_breadth = 1.0
        g.active_offensive_etfs = []
        g.entry_date = None
        g.entry_value = None
        g.peak_value = None
        g.hold_days = 0
        g.confirmed_reversal = False
        g.reclaimed_ma10 = False
        g.reclaimed_ma20 = False

    else:
        if g.state in ('DEFENSE', 'ARMED'):
            other_def = FALLBACK_DEFENSIVE_ETF if def_etf == PRIMARY_DEFENSIVE_ETF else PRIMARY_DEFENSIVE_ETF
            if other_def in context.portfolio.positions:
                order_target_value(other_def, 0)

            if (not current_data[def_etf].paused) and (current_data[def_etf].last_price > 0):
                target_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
                cur_val = (
                    context.portfolio.positions[def_etf].value
                    if def_etf in context.portfolio.positions else 0.0
                )
                if abs(target_val - cur_val) > max(MIN_TRADE_VALUE, target_val * 0.03):
                    order_target_value(def_etf, target_val)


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
        '=== 冰点宽度抄底交易汇总: 共%d笔, 胜率%.1f%%, 笔均收益%+.2f%%, 平均持仓%.1f天 ===',
        n, win_rate, avg_ret, avg_days
    )
    for idx, rec in enumerate(g.trade_records, 1):
        log.info(
            '  #%02d %s -> %s (%2d天) %+6.2f%% | %s',
            idx, rec['entry_date'], rec['exit_date'], rec['hold_days'], rec['ret_pct'], rec['reason']
        )
