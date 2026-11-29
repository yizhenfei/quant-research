# -*- coding: utf-8 -*-
"""
A股全市场「冰点宽度（Market Breadth）」抄底策略（聚宽版）

核心思路：
1. 市场宽度指标（Breadth_20）：
   每日收盘后统计中证800成分股（000906.XSHG，剔除停牌与次新）中，
   收盘价站在 20 日均线上方的股票占比：
       Breadth_20 = Count(Close_i > MA20_i) / N_total
2. 状态机与交易逻辑（严格右侧确认，不接下跌途中的飞刀）：
   - 平时（DEFENSE）：100% 持有国债 ETF（511010.XSHG）。
   - 冰点警戒（ARMED）：当 Breadth_20 跌破 12%（BREADTH_ENTRY_LOW = 0.12），
     进入冰点警戒态，暂不入场，等待市场情绪见底拐头。
   - 右侧拐头入场（ARMED -> OFFENSE）：
     处于冰点警戒态时，若昨日 Breadth_20 出现首次向上拐头回升
     （Breadth_20[t] > Breadth_20[t-1] + MIN_REBOUND_STEP 或重新站回 15%），
     次日开盘清仓国债 ETF，等权买入中证500 ETF（510500.XSHG）+ 中证1000 ETF（512100.XSHG）。
   - 止盈/风控退出（OFFENSE -> DEFENSE）：
     满足以下任一条件，次日开盘全部清仓换回国债 ETF：
       a) 宽度过热止盈：Breadth_20 >= 55%（修复至中性偏热区）
       b) 短期均线跟踪止盈：入场后组合曾经站上 10 日均线，随后重新跌破 10 日均线（熊市弱反抽保护）
       c) 跟踪回撤止盈/止损：组合净值自持仓期最高点回撤 >= 6%
"""

from jqdata import *
import numpy as np


# ==============================================================================
# 策略参数配置区
# ==============================================================================

# 宽度统计股票池（'000906.XSHG' = 中证800，代表 A 股大中小盘主流标的且回测高效）
BREADTH_INDEX = '000906.XSHG'
BREADTH_MA_WINDOW = 20          # 市场宽度均线周期（20日线）

# 进攻与防守标的
OFFENSIVE_ETFS = [
    '510500.XSHG',              # 中证500ETF（2013-03-15 上市）
    '512100.XSHG',              # 中证1000ETF（2016-11-04 上市）
]
DEFENSIVE_ETF = '511010.XSHG'   # 国债ETF（2013-03-25 上市）

# 入场参数（冰点触发 + 右侧拐头）
BREADTH_ENTRY_LOW = 0.12        # 冰点阈值：12%
BREADTH_RECLAIM = 0.15          # 或直接站回 15% 确认右侧
MIN_REBOUND_STEP = 0.005        # 向上拐头最小回升幅度（0.5个百分点，过滤微小噪音）
COOLDOWN_DAYS = 3               # 止损/退出后的冷却天数，避免连续震荡反复打脸

# 离场参数（宽度过热 + 短期跟踪止盈）
BREADTH_EXIT_HIGH = 0.55        # 宽度修复止盈阈值：55%
TRAILING_STOP_PCT = 0.06        # 持仓期高点跟踪回撤止盈/止损：6%
USE_MA_TRAIL_EXIT = True        # 是否启用“站上短均线后再跌破”跟踪止盈（熊市防阴跌核心）
EXIT_MA_WINDOW = 10             # 跟踪止盈均线周期（10日线）

# 交易与风控参数
BENCHMARK_CODE = '000300.XSHG'
CASH_BUFFER_RATIO = 0.003       # 0.3% 现金缓冲
MIN_TRADE_VALUE = 2000.0        # 最小调仓金额
COMMISSION_RATE = 0.0002        # ETF 佣金万二
MIN_COMMISSION = 5.0
SLIPPAGE_RATE = 0.0005          # 滑点万五


# ==============================================================================
# 聚宽生命周期函数
# ==============================================================================

def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)

    # ETF 免印花税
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

    # 策略状态机变量
    g.state = 'DEFENSE'             # 'DEFENSE' / 'ARMED' / 'OFFENSE'
    g.prev_breadth = None           # 前一日 Breadth_20
    g.panic_min_breadth = 1.0       # 本轮冰点最低宽度
    g.cooldown_left = 0             # 退出后冷却计数

    # 进攻持仓跟踪变量
    g.entry_date = None
    g.entry_value = None
    g.entry_breadth = None
    g.peak_value = None
    g.hold_days = 0
    g.reclaimed_ma = False          # 进攻期间是否已站上跟踪均线

    # 交易统计
    g.trade_records = []

    # 每日开盘前计算昨日收盘宽度信号，开盘时执行调仓
    run_daily(before_open_calc, time='before_open')
    run_daily(on_market_open, time='open')


def calc_market_breadth(end_date):
    """
    计算截至 end_date（含）当日及前一日的 Breadth_20：
    返回 (breadth_today, breadth_prev, valid_count)
    """
    stocks = get_index_stocks(BREADTH_INDEX, date=end_date)
    if not stocks:
        return None, None, 0

    bars_needed = BREADTH_MA_WINDOW + 1
    df = get_price(
        stocks,
        end_date=end_date,
        count=bars_needed,
        frequency='daily',
        fields=['close', 'paused'],
        fq='pre',
        panel=False,
    )
    if df is None or df.empty:
        return None, None, 0

    close_pivot = df.pivot(index='time', columns='code', values='close')
    paused_pivot = df.pivot(index='time', columns='code', values='paused')

    if len(close_pivot) < bars_needed:
        return None, None, 0

    # 当日（t = -1）统计：使用最近 20 日收盘价
    c_today_win = close_pivot.iloc[-BREADTH_MA_WINDOW:]
    p_today = paused_pivot.iloc[-1]
    valid_today = (p_today == 0) & c_today_win.notna().all(axis=0)
    n_today = int(valid_today.sum())
    if n_today == 0:
        return None, None, 0

    ma20_today = c_today_win.loc[:, valid_today].mean(axis=0)
    close_today = c_today_win.iloc[-1].loc[valid_today]
    breadth_today = float((close_today > ma20_today).sum()) / n_today

    # 前一日（t = -2）统计：使用倒数第 21 到倒数第 2 日收盘价
    c_prev_win = close_pivot.iloc[-(BREADTH_MA_WINDOW + 1):-1]
    p_prev = paused_pivot.iloc[-2]
    valid_prev = (p_prev == 0) & c_prev_win.notna().all(axis=0)
    n_prev = int(valid_prev.sum())
    if n_prev == 0:
        breadth_prev = breadth_today
    else:
        ma20_prev = c_prev_win.loc[:, valid_prev].mean(axis=0)
        close_prev = c_prev_win.iloc[-1].loc[valid_prev]
        breadth_prev = float((close_prev > ma20_prev).sum()) / n_prev

    return breadth_today, breadth_prev, n_today


def check_offensive_above_ma(end_date, window):
    """检查进攻 ETF 组合截至 end_date 是否整体站在 window 日均线上方。"""
    above_count = 0
    valid_count = 0
    for code in OFFENSIVE_ETFS:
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
    """盘前基于昨日收盘数据计算信号并更新目标状态。"""
    prev_date = context.previous_date
    breadth_today, breadth_prev, n_valid = calc_market_breadth(prev_date)

    g.target_action = 'HOLD'
    g.signal_reason = ''

    if breadth_today is None:
        return

    # 冷却计数递减
    if g.cooldown_left > 0:
        g.cooldown_left -= 1

    # 记录净值指标供曲线观测
    record(breadth_pct=round(breadth_today * 100.0, 2))

    # 状态机流转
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

        # 右侧拐头确认：宽度较前一日明显回升，或直接站回 15%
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
        total_val = context.portfolio.total_value
        if g.peak_value is None or total_val > g.peak_value:
            g.peak_value = total_val

        drawdown_from_peak = (g.peak_value - total_val) / g.peak_value if g.peak_value > 0 else 0.0
        above_ma = check_offensive_above_ma(prev_date, EXIT_MA_WINDOW)
        if above_ma:
            g.reclaimed_ma = True

        # 退出条件检查
        if breadth_today >= BREADTH_EXIT_HIGH:
            g.target_action = 'EXIT_TO_DEFENSE'
            g.signal_reason = '宽度修复止盈(Breadth_20=%.2f%% >= %.0f%%)' % (
                breadth_today * 100, BREADTH_EXIT_HIGH * 100
            )
        elif drawdown_from_peak >= TRAILING_STOP_PCT:
            g.target_action = 'EXIT_TO_DEFENSE'
            g.signal_reason = '跟踪回撤止盈/止损(高点回撤%.2f%% >= %.0f%%)' % (
                drawdown_from_peak * 100, TRAILING_STOP_PCT * 100
            )
        elif USE_MA_TRAIL_EXIT and g.reclaimed_ma and (not above_ma):
            g.target_action = 'EXIT_TO_DEFENSE'
            g.signal_reason = '跌破MA%d跟踪止盈线(Breadth_20=%.2f%%)' % (
                EXIT_MA_WINDOW, breadth_today * 100
            )

    g.prev_breadth = breadth_today


def on_market_open(context):
    """开盘执行调仓。"""
    current_data = get_current_data()

    if g.target_action == 'ENTER_OFFENSE':
        # 1. 清仓国债 ETF
        if DEFENSIVE_ETF in context.portfolio.positions:
            order_target_value(DEFENSIVE_ETF, 0)

        # 2. 等权买入可交易的进攻 ETF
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
            g.entry_date = context.current_dt.date()
            g.entry_value = context.portfolio.total_value
            g.peak_value = g.entry_value
            g.hold_days = 0
            g.reclaimed_ma = False
            log.info('[%s] 买入进攻组合(%s): %s', g.entry_date, ','.join(tradable), g.signal_reason)

    elif g.target_action == 'EXIT_TO_DEFENSE':
        # 1. 清仓进攻 ETF
        for c in list(context.portfolio.positions.keys()):
            if c in OFFENSIVE_ETFS:
                order_target_value(c, 0)

        # 2. 全仓换回国债 ETF
        if (not current_data[DEFENSIVE_ETF].paused) and (current_data[DEFENSIVE_ETF].last_price > 0):
            target_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
            order_target_value(DEFENSIVE_ETF, target_val)

        ret_pct = (
            (context.portfolio.total_value / g.entry_value - 1.0) * 100.0
            if g.entry_value and g.entry_value > 0 else 0.0
        )
        exit_date = context.current_dt.date()
        g.trade_records.append({
            'entry_date': str(g.entry_date),
            'exit_date': str(exit_date),
            'hold_days': g.hold_days,
            'ret_pct': round(ret_pct, 2),
            'reason': g.signal_reason,
        })
        log.info(
            '[%s] 清仓换回国债: 持仓%d天, 单笔收益%+.2f%%, 原因=%s',
            exit_date, g.hold_days, ret_pct, g.signal_reason
        )

        g.state = 'DEFENSE'
        g.cooldown_left = COOLDOWN_DAYS
        g.panic_min_breadth = 1.0
        g.entry_date = None
        g.entry_value = None
        g.peak_value = None
        g.hold_days = 0
        g.reclaimed_ma = False

    else:
        # 平时防守态/警戒态确保满仓持有国债 ETF（处理初始建仓与闲置现金）
        if g.state in ('DEFENSE', 'ARMED'):
            if (not current_data[DEFENSIVE_ETF].paused) and (current_data[DEFENSIVE_ETF].last_price > 0):
                target_val = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
                cur_val = (
                    context.portfolio.positions[DEFENSIVE_ETF].value
                    if DEFENSIVE_ETF in context.portfolio.positions else 0.0
                )
                if abs(target_val - cur_val) > max(MIN_TRADE_VALUE, target_val * 0.03):
                    order_target_value(DEFENSIVE_ETF, target_val)


def on_strategy_end(context):
    """回测结束打印完整交易统计摘要。"""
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
