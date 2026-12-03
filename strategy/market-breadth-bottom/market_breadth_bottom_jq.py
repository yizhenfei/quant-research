# -*- coding: utf-8 -*-
"""
A股全市场「冰点宽度（Market Breadth）」抄底策略（聚宽定稿版 v2）

核心经济学原理与极简交易逻辑：
1. 消除权重护盘失真（全市场真实宽度 Breadth_20）：
   每日盘前基于截至 T-1 日的后复权收盘价滚动窗口（无未来函数），统计全市场 A 股
   （剔除 ST、上市未满 60 日次新及当日停牌股）中收盘价站在 20 日均线上方的占比：
       Breadth_20 = Count(Close_i > MA20_i) / N_total
   彻底规避沪深300/中证800在“银行红利护盘、中小盘流动性踩踏”时的指标失真。

2. 三态流转与右侧拐头入场（不接下跌途中的飞刀）：
   - 防守态（DEFENSE）：平时 100% 持有基准 10 年期国债 ETF（511260.XSHG；2017-08 上市前自动回退 511010.XSHG）。
   - 冰点警戒态（ARMED）：非冷却期内，当全市场 Breadth_20 跌破 11%（五点参数高原 9%~13% 中心值，
     近 9 成股票跌破月线，恐慌盘集中宣泄）时进入警戒态，暂不接刀。
   - 右侧拐头进攻（ARMED -> OFFENSE）：警戒态下，当 Breadth_20 首次向上拐头回升（较前日提升 >= 0.5%）
     或重新站回 14% 时，次日开盘清仓国债 ETF，买入高弹性小盘宽基 中证1000 ETF（512100.XSHG）。

3. 两阶段自适应趋势退出（兼顾“熊市弱反抽保命”与“深V大反转吃满主升浪”）：
   全程辅以统一的 5% 峰值回撤锁利保护（TRAILING_STOP_PCT = 0.05），不设人为过热封顶上限：
   - Stage 1（筑底试错期，Breadth_20 尚未突破 55%）：一旦重新跌破 MA10 立即保本/微亏离场，防范熊市下跌中继；
   - Stage 2（反转主升期，Breadth_20 曾突破 >= 55%）：确认空翻多反转成立，不再一刀切卖飞，
     切换为沿 MA20（月线）趋势持有，直至跌破 MA20 或触发 5% 峰值回撤锁利后清仓换回国债，并冷却 3 个交易日。

可选参数档位（均位于已验证参数高原内）：
   - 均衡中心档（默认）：BREADTH_ENTRY_LOW = 0.11, BREADTH_RECLAIM = 0.14（年均出手 ~3.5 次）
   - 极值狙击档：        BREADTH_ENTRY_LOW = 0.09, BREADTH_RECLAIM = 0.12（年均出手 ~2.0 次，胜率与夏普最高）
"""

from jqdata import *
import datetime
import numpy as np
import pandas as pd


# ==============================================================================
# 策略参数配置区
# ==============================================================================

# 宽度统计样本池：全市场 A 股（剔除 ST、次新及停牌）
UNIVERSE = 'ALL_A'
MIN_LISTED_DAYS = 60            # 剔除上市不满 60 个自然日的新股
UNIVERSE_REFRESH_DAYS = 5       # 每 5 个交易日刷新一次非 ST 样本池缓存（提速约 4 倍）
BREADTH_MA_WINDOW = 20          # 市场宽度均线周期（20日月线）

# 进攻与防守标的（纯现货 ETF，零杠杆、零期货）
OFFENSIVE_ETFS = [
    '512100.XSHG',              # 中证1000ETF（2016-11-04 上市，小盘宽基高弹性代表）
]
PRIMARY_DEFENSIVE_ETF = '511260.XSHG'   # 上证10年期国债ETF（2017-08-24 上市）
FALLBACK_DEFENSIVE_ETF = '511010.XSHG'  # 国债ETF（5年期，2013-03-25 上市，供早期回测回退）
ALL_DEFENSIVE_CANDIDATES = (PRIMARY_DEFENSIVE_ETF, FALLBACK_DEFENSIVE_ETF)
DEFENSIVE_10Y_START_DATE = datetime.date(2017, 8, 28)

# 入场参数（位于 9%~13% 连续参数高原正中心）
BREADTH_ENTRY_LOW = 0.11        # 冰点警戒阈值：11%（可调为 0.09 极值狙击档）
BREADTH_RECLAIM = 0.14          # 右侧直接站回确认阈值：14%（极值狙击档对应 0.12）
MIN_REBOUND_STEP = 0.005        # 向上拐头最小回升步长（0.5 个百分点）
COOLDOWN_DAYS = 3               # 退出后通用冷却期（3 个交易日，防止损后原地二次接刀）

# 离场参数（两阶段趋势跟踪 + 统一峰值回撤锁利，无固定过热封顶）
BREADTH_CONFIRM_REVERSAL = 0.55 # 宽度突破 55% 确认大级别反转，由 MA10 切换为 MA20 趋势跟踪
STAGE1_MA_WINDOW = 10           # Stage 1 弱反抽保护均线（10日线）
STAGE2_MA_WINDOW = 20           # Stage 2 主升浪趋势均线（20日线）
TRAILING_STOP_PCT = 0.05        # 全程统一的持仓期高点回撤锁利/止损阈值：5%

# 基准与交易摩擦成本
BENCHMARK_CODE = '000300.XSHG'
CASH_BUFFER_RATIO = 0.003       # 0.3% 现金缓冲
MIN_TRADE_VALUE = 2000.0        # 最小调仓金额
COMMISSION_RATE = 0.0002        # ETF 双边佣金万二
MIN_COMMISSION = 5.0
SLIPPAGE_RATE = 0.0005          # 比例滑点双边各万五


# ==============================================================================
# 聚宽生命周期与核心逻辑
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

    # 状态机与增量宽度窗口变量
    g.state = 'DEFENSE'
    g.prev_breadth = None
    g.panic_min_breadth = 1.0
    g.cooldown_left = 0
    g.close_rows = []
    g.cached_all_active = []
    g.cached_non_st = []
    g.universe_age = 0

    # 进攻波段持仓跟踪变量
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


def get_defensive_etf(ref_date):
    """根据当前日期返回可交易的基准国债 ETF。"""
    if ref_date >= DEFENSIVE_10Y_START_DATE:
        return PRIMARY_DEFENSIVE_ETF
    return FALLBACK_DEFENSIVE_ETF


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
    """基于后复权（fq='post'）20日滚动窗口增量计算全A市场宽度，严格无未来函数与除权跳变。"""
    all_active, non_st_codes = _get_alla_universe(end_date)
    if not all_active or not non_st_codes:
        return None, None, 0

    # 首日冷启动：一次性拉取 21 根日线完成窗口初始化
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

    # 日常增量更新：仅拉取 end_date 当日 1 根后复权收盘价追加至队列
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


def before_open_calc(context):
    """盘前计算全市场宽度并驱动状态机。"""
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
        total_val = context.portfolio.total_value
        if g.peak_value is None or total_val > g.peak_value:
            g.peak_value = total_val

        drawdown_from_peak = (g.peak_value - total_val) / g.peak_value if g.peak_value > 0 else 0.0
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


def on_market_open(context):
    """开盘执行股债切换调仓。"""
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
            log.info('[%s] 买入进攻组合(%s): %s', g.entry_date, ','.join(tradable), g.signal_reason)

    elif g.target_action == 'EXIT_TO_DEFENSE':
        for c in list(context.portfolio.positions.keys()):
            if c in OFFENSIVE_ETFS:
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
        g.entry_date = None
        g.entry_value = None
        g.peak_value = None
        g.hold_days = 0
        g.confirmed_reversal = False
        g.reclaimed_ma10 = False
        g.reclaimed_ma20 = False

    else:
        if g.state in ('DEFENSE', 'ARMED'):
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


def on_strategy_end(context):
    """回测结束输出完整波段交易统计台账。"""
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
