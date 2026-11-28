# -*- coding: utf-8 -*-
"""
多资产宽基 ETF「顺势急跌 + 恐慌极值」双模脉冲策略（聚宽版）

策略核心思路：
    在低相关的 8 只高流动性核心宽基/商品 ETF 池中捕捉极短线超跌均值回归，
    闲置资金全部停泊在国债 ETF 中获取稳健底仓收益。

标的池：
    - 权益/商品进攻池（8只）：
        沪深300 (510300.XSHG)、中证500 (510500.XSHG)、中证1000 (512100.XSHG)、
        创业板 (159915.XSHE)、红利ETF (510880.XSHG)、纳指ETF (513100.XSHG)、
        标普500 (513500.XSHG)、黄金ETF (518880.XSHG)
    - 闲置停泊底仓：
        10年期国债ETF (511260.XSHG)，若未上市则自动回退至5年期国债ETF (511010.XSHG)

双模入场规则（严格基于截至昨日收盘的前复权数据，次日开盘执行，无未来函数）：
    - 模式一（上升趋势急跌回调）：Close > MA(120) 且 Wilder RSI(2) < 10
    - 模式二（下降趋势极端恐慌）：Close <= MA(120) 且 Z-Score(20) < -2.3 且 Wilder RSI(2) < 5
    - 槽位冲突排序：按 RSI(2) 升序（越超卖越优先），次按 Z-Score(20) 升序

快进快出离场规则（次日开盘执行）：
    - 止盈：昨日收盘价站上 5 日均线（Close > MA(5)）
    - 时间止损：持有满 8 个交易日仍未站上 MA(5)，无条件清仓回债

仓位管理：
    - 最多同时持有 3 只进攻 ETF，每槽位分配约 33% 总资产（保留 0.5% 现金缓冲）
    - 剩余闲置资金全部停泊在国债 ETF 中
"""

from jqdata import *
import numpy as np


# ==============================================================================
# 策略参数配置区
# ==============================================================================

# 进攻 ETF 池（8只核心高流动性宽基/商品 ETF）
OFFENSIVE_ETFS = [
    '510300.XSHG',  # 沪深300ETF
    '510500.XSHG',  # 中证500ETF
    '512100.XSHG',  # 中证1000ETF
    '159915.XSHE',  # 创业板ETF
    '510880.XSHG',  # 红利ETF
    '513100.XSHG',  # 纳指ETF
    '513500.XSHG',  # 标普500ETF
    '518880.XSHG',  # 黄金ETF
]

# 闲置停泊底仓（按优先级选择已上市标的）
SAFE_HAVEN_ETFS = [
    '511260.XSHG',  # 10年期国债ETF (2017-08-24 上市)
    '511010.XSHG',  # 5年期国债ETF (2013-03-25 上市，回退用)
]

# 指标参数
MA_TREND_WINDOW = 120     # 长期趋势均线周期
MA_EXIT_WINDOW = 5        # 止盈均线周期
BB_WINDOW = 20            # 布林带 Z-Score 周期
RSI_PERIOD = 2            # 极短周期 RSI
RSI_CALC_BARS = 60        # 计算 Wilder RSI 的历史长度（保证平滑收敛）

# 双模触发阈值
MODE1_RSI_THRESHOLD = 10.0     # 模式一：Close > MA(120) 且 RSI(2) < 10
MODE2_ZSCORE_THRESHOLD = -2.3  # 模式二：Close <= MA(120) 且 Z-Score(20) < -2.3
MODE2_RSI_THRESHOLD = 5.0      # 模式二：且 RSI(2) < 5

# 离场与仓位参数
MAX_HOLD_DAYS = 8         # 时间止损：持有满 8 个交易日未站上 MA(5) 则次日开盘清仓
MAX_SLOTS = 3             # 最大同时持仓进攻 ETF 数量
CASH_BUFFER_RATIO = 0.005 # 现金缓冲比例（0.5%）
MIN_TRADE_VALUE = 2000.0  # 最小调仓金额（元）

# 基准与交易成本
BENCHMARK_CODE = '000300.XSHG'
COMMISSION_RATE = 0.0002  # ETF 佣金万二
MIN_COMMISSION = 5.0      # 最低佣金 5 元
SLIPPAGE_RATE = 0.001     # 比例滑点 0.1%

VERBOSE_LOG = False


# ==============================================================================
# 指标计算辅助函数
# ==============================================================================

def calc_wilder_rsi(closes, period=2):
    """
    计算标准 Wilder 平滑 RSI（与 TA-Lib / Connors RSI(2) 定义一致）。
    输入 closes 为按时间升序排列的一维数组，长度应远大于 period。
    """
    if len(closes) < period + 1:
        return np.nan

    diffs = np.diff(closes)
    gains = np.where(diffs > 0, diffs, 0.0)
    losses = np.where(diffs < 0, -diffs, 0.0)

    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0

    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def get_etf_indicators(code):
    """
    基于截至昨日收盘的前复权日线数据，计算 MA(120)、MA(5)、Z-Score(20) 与 RSI(2)。
    若历史数据不足或无效，返回 None。
    """
    bars_needed = max(MA_TREND_WINDOW, BB_WINDOW, RSI_CALC_BARS) + 5
    hist = attribute_history(
        code,
        bars_needed,
        unit='1d',
        fields=['close'],
        skip_paused=True,
        df=False,
        fq='pre',
    )
    closes = hist.get('close', None)
    if closes is None:
        return None

    closes = np.asarray(closes, dtype=float)
    closes = closes[~np.isnan(closes)]
    if len(closes) < MA_TREND_WINDOW:
        return None

    last_close = float(closes[-1])
    ma120 = float(np.mean(closes[-MA_TREND_WINDOW:]))
    ma5 = float(np.mean(closes[-MA_EXIT_WINDOW:]))

    bb_slice = closes[-BB_WINDOW:]
    ma20 = float(np.mean(bb_slice))
    std20 = float(np.std(bb_slice, ddof=0))
    if std20 <= 1e-9:
        zscore20 = 0.0
    else:
        zscore20 = (last_close - ma20) / std20

    rsi_slice = closes[-RSI_CALC_BARS:] if len(closes) >= RSI_CALC_BARS else closes
    rsi2 = calc_wilder_rsi(rsi_slice, period=RSI_PERIOD)
    if np.isnan(rsi2):
        return None

    return {
        'close': last_close,
        'ma120': ma120,
        'ma5': ma5,
        'ma20': ma20,
        'zscore20': zscore20,
        'rsi2': rsi2,
    }


def is_tradable(code, current_data, side='buy'):
    """检查标的今日是否可交易（已上市、未停牌、未涨跌停）。"""
    try:
        cd = current_data[code]
    except Exception:
        return False
    if cd is None or cd.paused:
        return False
    price = cd.last_price
    if price is None or np.isnan(price) or price <= 0:
        return False
    if side == 'buy' and cd.high_limit is not None and cd.high_limit > 0 and price >= cd.high_limit * 0.999:
        return False
    if side == 'sell' and cd.low_limit is not None and cd.low_limit > 0 and price <= cd.low_limit * 1.001:
        return False
    return True


def select_safe_haven(current_date, current_data):
    """选择当前已上市且可交易的闲置停泊国债 ETF。"""
    for code in SAFE_HAVEN_ETFS:
        info = get_security_info(code)
        if info is None:
            continue
        if info.start_date <= current_date and is_tradable(code, current_data, side='buy'):
            return code
    return None


# ==============================================================================
# 聚宽生命周期函数
# ==============================================================================

def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    log.set_level('order', 'error')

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

    # 记录每只已持仓进攻 ETF 的持仓状态：{code: {'hold_days': int, 'mode': int, 'entry_price': float}}
    g.pos_meta = {}

    # 统计信息
    g.stats = {
        'mode1_entries': 0,
        'mode2_entries': 0,
        'take_profit_exits': 0,
        'time_stop_exits': 0,
        'mode1_wins': 0,
        'mode1_closed': 0,
        'mode2_wins': 0,
        'mode2_closed': 0,
    }

    run_daily(trade_at_open, time='open')


def trade_at_open(context):
    current_date = context.current_dt.date()
    current_data = get_current_data()

    # 同步持仓元数据，清除已被意外清仓的记录
    for code in list(g.pos_meta.keys()):
        pos = context.portfolio.positions.get(code, None)
        if pos is None or pos.total_amount <= 0:
            del g.pos_meta[code]

    # 计算全部已上市进攻 ETF 的最新指标（严格基于昨日收盘）
    indicators = {}
    for code in OFFENSIVE_ETFS:
        info = get_security_info(code)
        if info is None or info.start_date > current_date:
            continue
        ind = get_etf_indicators(code)
        if ind is not None:
            indicators[code] = ind

    # ------------------------------------------------------------------
    # 第一步：检查已持仓进攻 ETF 的离场条件（止盈或时间止损）
    # ------------------------------------------------------------------
    for code in list(g.pos_meta.keys()):
        pos = context.portfolio.positions.get(code, None)
        if pos is None or pos.total_amount <= 0:
            del g.pos_meta[code]
            continue

        meta = g.pos_meta[code]
        ind = indicators.get(code, None)

        should_exit = False
        exit_reason = ''

        if ind is not None and ind['close'] > ind['ma5']:
            should_exit = True
            exit_reason = 'take_profit'
        elif meta['hold_days'] >= MAX_HOLD_DAYS:
            should_exit = True
            exit_reason = 'time_stop'

        if should_exit:
            if is_tradable(code, current_data, side='sell'):
                exit_price = current_data[code].last_price
                order_target_value(code, 0)
                if exit_reason == 'take_profit':
                    g.stats['take_profit_exits'] += 1
                else:
                    g.stats['time_stop_exits'] += 1

                is_win = exit_price > meta['entry_price']
                if meta['mode'] == 1:
                    g.stats['mode1_closed'] += 1
                    if is_win:
                        g.stats['mode1_wins'] += 1
                else:
                    g.stats['mode2_closed'] += 1
                    if is_win:
                        g.stats['mode2_wins'] += 1

                if VERBOSE_LOG:
                    log.info(
                        '[%s] 卖出 %s | 模式%d | 原因=%s | 持仓%d天 | 盈亏=%.2f%%'
                        % (
                            current_date,
                            code,
                            meta['mode'],
                            exit_reason,
                            meta['hold_days'],
                            (exit_price / meta['entry_price'] - 1.0) * 100.0,
                        )
                    )
                del g.pos_meta[code]
            else:
                meta['hold_days'] += 1
        else:
            meta['hold_days'] += 1

    # ------------------------------------------------------------------
    # 第二步：筛选双模入场信号（仅针对当前未持有的进攻 ETF）
    # ------------------------------------------------------------------
    held_offensive = set(g.pos_meta.keys())
    free_slots = MAX_SLOTS - len(held_offensive)
    candidates = []

    if free_slots > 0:
        for code, ind in indicators.items():
            if code in held_offensive:
                continue
            if not is_tradable(code, current_data, side='buy'):
                continue

            mode = None
            if ind['close'] > ind['ma120'] and ind['rsi2'] < MODE1_RSI_THRESHOLD:
                mode = 1
            elif (
                ind['close'] <= ind['ma120']
                and ind['zscore20'] < MODE2_ZSCORE_THRESHOLD
                and ind['rsi2'] < MODE2_RSI_THRESHOLD
            ):
                mode = 2

            if mode is not None:
                candidates.append((ind['rsi2'], ind['zscore20'], code, mode, ind))

        # 槽位不足时，按 RSI(2) 越低越优先（次按 Z-Score(20) 越低越优先）
        candidates.sort(key=lambda x: (x[0], x[1]))
        to_buy = candidates[:free_slots]
    else:
        to_buy = []

    # ------------------------------------------------------------------
    # 第三步：计算槽位资金，必要时先赎回国债底仓，再买入进攻 ETF
    # ------------------------------------------------------------------
    total_value = context.portfolio.total_value
    investable_value = total_value * (1.0 - CASH_BUFFER_RATIO)
    slot_value = investable_value / float(MAX_SLOTS)

    if to_buy:
        needed_cash = slot_value * len(to_buy)
        available_cash = context.portfolio.available_cash

        if available_cash < needed_cash:
            shortfall = needed_cash - available_cash
            # 从当前持有的国债 ETF 中按需赎回
            for bond_code in SAFE_HAVEN_ETFS:
                if shortfall <= 0:
                    break
                bpos = context.portfolio.positions.get(bond_code, None)
                if bpos is None or bpos.total_amount <= 0:
                    continue
                if not is_tradable(bond_code, current_data, side='sell'):
                    continue
                bond_val = bpos.value
                # 多预留 0.3% 覆盖滑点与手续费
                target_bond_val = max(0.0, bond_val - shortfall * 1.003)
                if target_bond_val < MIN_TRADE_VALUE:
                    target_bond_val = 0.0
                order_target_value(bond_code, target_bond_val)
                shortfall -= (bond_val - target_bond_val)

        # 依次买入新触发信号的进攻 ETF
        for _, _, code, mode, ind in to_buy:
            avail = context.portfolio.available_cash
            buy_val = min(slot_value, avail * 0.998)
            if buy_val < MIN_TRADE_VALUE:
                continue
            order_target_value(code, buy_val)
            entry_price = current_data[code].last_price
            g.pos_meta[code] = {
                'hold_days': 1,
                'mode': mode,
                'entry_price': entry_price,
            }
            if mode == 1:
                g.stats['mode1_entries'] += 1
            else:
                g.stats['mode2_entries'] += 1

            if VERBOSE_LOG:
                log.info(
                    '[%s] 买入 %s | 模式%d | RSI2=%.2f | Z20=%.2f | 金额=%.0f'
                    % (current_date, code, mode, ind['rsi2'], ind['zscore20'], buy_val)
                )

    # ------------------------------------------------------------------
    # 第四步：闲置资金全部停泊在国债 ETF 中
    # ------------------------------------------------------------------
    safe_code = select_safe_haven(current_date, current_data)
    if safe_code is not None:
        # 若持有旧的回退国债且当前主停泊国债已可用，则切换
        for other_bond in SAFE_HAVEN_ETFS:
            if other_bond == safe_code:
                continue
            opos = context.portfolio.positions.get(other_bond, None)
            if opos is not None and opos.total_amount > 0 and is_tradable(other_bond, current_data, side='sell'):
                order_target_value(other_bond, 0)

        reserve_cash = total_value * CASH_BUFFER_RATIO
        excess_cash = context.portfolio.available_cash - reserve_cash
        if excess_cash >= MIN_TRADE_VALUE:
            current_bond_val = 0.0
            bpos = context.portfolio.positions.get(safe_code, None)
            if bpos is not None and bpos.total_amount > 0:
                current_bond_val = bpos.value
            order_target_value(safe_code, current_bond_val + excess_cash)


def on_strategy_end(context):
    m1_wr = (
        100.0 * g.stats['mode1_wins'] / g.stats['mode1_closed']
        if g.stats['mode1_closed'] > 0
        else 0.0
    )
    m2_wr = (
        100.0 * g.stats['mode2_wins'] / g.stats['mode2_closed']
        if g.stats['mode2_closed'] > 0
        else 0.0
    )
    log.info(
        '=== 策略交易统计 ===\n'
        '模式一(顺势急跌)入场: %d 次 | 已平仓: %d 次 | 胜率: %.1f%%\n'
        '模式二(熊市恐慌)入场: %d 次 | 已平仓: %d 次 | 胜率: %.1f%%\n'
        '离场分布: MA5止盈 %d 次 | 8日时间止损 %d 次'
        % (
            g.stats['mode1_entries'],
            g.stats['mode1_closed'],
            m1_wr,
            g.stats['mode2_entries'],
            g.stats['mode2_closed'],
            m2_wr,
            g.stats['take_profit_exits'],
            g.stats['time_stop_exits'],
        )
    )
