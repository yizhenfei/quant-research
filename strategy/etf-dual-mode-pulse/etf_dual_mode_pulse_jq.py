# -*- coding: utf-8 -*-
"""
多资产宽基 ETF「顺势急跌 + 恐慌极值」双模脉冲策略（聚宽版 — 纯 A 股四大宽基单变量实验版）

策略核心思路：
    聚焦纯 A 股四大核心宽基 ETF（沪深300、中证500、中证1000、创业板），
    不配国债底仓（纯躺现金），严格单变量验证各项交易直觉改进。

单变量实验开关：
    - MODE2_REQUIRE_STABILIZE:
        False = 基线（次日开盘直接买）
        True  = 实验A（3日内出现过模式二恐慌极值，且昨日收阳止跌 Close > Open 且 Close <= MA5）
    - MODE1_EXIT_MODE:
        'ma5'        = 基线（Close > MA5 止盈，8日时间止损）
        'ma10'       = 实验B1（仅把模式一止盈抬高到 Close > MA10，8日时间止损不变）
        'trend_ma20' = 实验B2（模式一趋势波段出场：未站上MA5前保留8日时间止损；一旦站上MA5激活保本止损并转为 Close < MA20 趋势离场）
"""

from jqdata import *
import numpy as np


# ==============================================================================
# 策略参数配置区
# ==============================================================================

# 进攻 ETF 池（剔除创业板，聚焦纯 A 股大中小盘三大核心宽基）
OFFENSIVE_ETFS = [
    '510300.XSHG',  # 沪深300ETF
    '510500.XSHG',  # 中证500ETF
    '512100.XSHG',  # 中证1000ETF
]

# 闲置停泊底仓（空列表 = 纯躺现金，纯粹检验策略自身收益）
SAFE_HAVEN_ETFS = []

# 单变量实验开关
MODE2_REQUIRE_STABILIZE = True   # 锁定实验A：模式二右侧收阳止跌确认
MODE2_PANIC_LOOKBACK = 3         # 模式二恐慌极值回看窗口（含昨日，3个交易日）
MODE1_EXIT_MODE = 'ma5'          # 锁定 MA(5) 快进快出

# 指标参数
MA_TREND_WINDOW = 120     # 长期趋势均线周期
MODE1_MA5_WINDOW = 5      # 5日均线
MODE1_MA10_WINDOW = 10    # 10日均线
MODE2_EXIT_WINDOW = 5     # 模式二止盈均线周期（已验证 MA5 优于 MA10）
BB_WINDOW = 20            # 布林带 Z-Score / MA20 周期
RSI_PERIOD = 2            # 极短周期 RSI
RSI_CALC_BARS = 60        # 计算 Wilder RSI 的历史长度（保证平滑收敛）

# 双模触发阈值
MODE1_RSI_THRESHOLD = 10.0     # 模式一：Close > MA(120) 且 RSI(2) < 10
MODE2_ZSCORE_THRESHOLD = -2.3  # 模式二：Close <= MA(120) 且 Z-Score(20) < -2.3
MODE2_RSI_THRESHOLD = 5.0      # 模式二：且 RSI(2) < 5

# 离场与仓位参数
MAX_HOLD_DAYS = 8         # 时间止损：持有满 8 个交易日未达止盈条件则次日开盘清仓
MAX_SLOTS = 2             # 集中仓位：最多同时持仓 2 只（每槽位 50% 仓位）
CASH_BUFFER_RATIO = 0.005 # 现金缓冲比例（0.5%）
MIN_TRADE_VALUE = 2000.0  # 最小调仓金额（元）

# 基准与交易成本
BENCHMARK_CODE = '000300.XSHG'
COMMISSION_RATE = 0.0002  # ETF 佣金万二
MIN_COMMISSION = 5.0      # 最低佣金 5 元
SLIPPAGE_RATE = 0.001     # 比例滑点 0.1%


# ==============================================================================
# 指标计算辅助函数
# ==============================================================================

def calc_wilder_rsi(closes, period=2):
    """计算标准 Wilder 平滑 RSI。"""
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
    """基于截至昨日收盘的前复权日线数据，计算 MA(120)/MA(20)/MA(10)/MA(5)、Z-Score(20)、RSI(2) 及近3日模式二恐慌状态。"""
    bars_needed = max(MA_TREND_WINDOW, BB_WINDOW, RSI_CALC_BARS) + MODE2_PANIC_LOOKBACK + 5
    hist = attribute_history(
        code,
        bars_needed,
        unit='1d',
        fields=['open', 'close'],
        skip_paused=True,
        df=False,
        fq='pre',
    )
    opens = hist.get('open', None)
    closes = hist.get('close', None)
    if opens is None or closes is None:
        return None

    opens = np.asarray(opens, dtype=float)
    closes = np.asarray(closes, dtype=float)
    valid_mask = (~np.isnan(opens)) & (~np.isnan(closes))
    opens = opens[valid_mask]
    closes = closes[valid_mask]
    if len(closes) < MA_TREND_WINDOW + MODE2_PANIC_LOOKBACK:
        return None

    last_open = float(opens[-1])
    last_close = float(closes[-1])
    ma120 = float(np.mean(closes[-MA_TREND_WINDOW:]))
    ma5 = float(np.mean(closes[-MODE1_MA5_WINDOW:]))
    ma10 = float(np.mean(closes[-MODE1_MA10_WINDOW:]))
    ma20 = float(np.mean(closes[-BB_WINDOW:]))

    bb_slice = closes[-BB_WINDOW:]
    std20 = float(np.std(bb_slice, ddof=0))
    zscore20 = 0.0 if std20 <= 1e-9 else (last_close - ma20) / std20

    rsi_slice = closes[-RSI_CALC_BARS:] if len(closes) >= RSI_CALC_BARS else closes
    rsi2 = calc_wilder_rsi(rsi_slice, period=RSI_PERIOD)
    if np.isnan(rsi2):
        return None

    # 检查近 MODE2_PANIC_LOOKBACK 个交易日内（含昨日）是否出现过模式二极端恐慌信号
    recent_mode2_panic = False
    for lag in range(MODE2_PANIC_LOOKBACK):
        end_idx = len(closes) - lag
        c_slice = closes[:end_idx]
        if len(c_slice) < MA_TREND_WINDOW:
            continue
        c_val = float(c_slice[-1])
        c_ma120 = float(np.mean(c_slice[-MA_TREND_WINDOW:]))
        if c_val > c_ma120:
            continue
        c_bb = c_slice[-BB_WINDOW:]
        c_ma20 = float(np.mean(c_bb))
        c_std20 = float(np.std(c_bb, ddof=0))
        c_z = 0.0 if c_std20 <= 1e-9 else (c_val - c_ma20) / c_std20
        c_rsi_slice = c_slice[-RSI_CALC_BARS:] if len(c_slice) >= RSI_CALC_BARS else c_slice
        c_rsi2 = calc_wilder_rsi(c_rsi_slice, period=RSI_PERIOD)
        if not np.isnan(c_rsi2) and c_z < MODE2_ZSCORE_THRESHOLD and c_rsi2 < MODE2_RSI_THRESHOLD:
            recent_mode2_panic = True
            break

    return {
        'open': last_open,
        'close': last_close,
        'ma120': ma120,
        'ma5': ma5,
        'ma10': ma10,
        'ma20': ma20,
        'zscore20': zscore20,
        'rsi2': rsi2,
        'recent_mode2_panic': recent_mode2_panic,
        'is_bull_bar': last_close > last_open,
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

    g.pos_meta = {}

    g.stats = {
        'mode1_entries': 0,
        'mode2_entries': 0,
        'take_profit_exits': 0,
        'breakeven_exits': 0,
        'time_stop_exits': 0,
        'mode1_wins': 0,
        'mode1_closed': 0,
        'mode1_tp': 0,
        'mode1_be': 0,
        'mode1_ts': 0,
        'mode1_pnl': 0.0,
        'mode1_ret_sum': 0.0,
        'mode2_wins': 0,
        'mode2_closed': 0,
        'mode2_tp': 0,
        'mode2_ts': 0,
        'mode2_pnl': 0.0,
        'mode2_ret_sum': 0.0,
        'per_etf': {
            c: {
                'm1_n': 0, 'm1_w': 0, 'm1_pnl': 0.0,
                'm2_n': 0, 'm2_w': 0, 'm2_pnl': 0.0,
            }
            for c in OFFENSIVE_ETFS
        },
    }

    run_daily(trade_at_open, time='open')


def trade_at_open(context):
    current_date = context.current_dt.date()
    current_data = get_current_data()

    for code in list(g.pos_meta.keys()):
        pos = context.portfolio.positions.get(code, None)
        if pos is None or pos.total_amount <= 0:
            del g.pos_meta[code]

    indicators = {}
    for code in OFFENSIVE_ETFS:
        info = get_security_info(code)
        if info is None or info.start_date > current_date:
            continue
        ind = get_etf_indicators(code)
        if ind is not None:
            indicators[code] = ind

    # ------------------------------------------------------------------
    # 第一步：检查已持仓进攻 ETF 的离场条件
    # ------------------------------------------------------------------
    exited_today = set()
    for code in list(g.pos_meta.keys()):
        pos = context.portfolio.positions.get(code, None)
        if pos is None or pos.total_amount <= 0:
            del g.pos_meta[code]
            continue

        meta = g.pos_meta[code]
        ind = indicators.get(code, None)

        open_price = None
        try:
            cd = current_data[code]
            if cd is not None and cd.last_price is not None and not np.isnan(cd.last_price):
                open_price = float(cd.last_price)
        except Exception:
            open_price = None

        should_exit = False
        exit_reason = ''

        if meta['mode'] == 1:
            if MODE1_EXIT_MODE == 'ma5':
                if ind is not None and ind['close'] > ind['ma5']:
                    should_exit = True
                    exit_reason = 'take_profit'
                elif meta['hold_days'] >= MAX_HOLD_DAYS:
                    should_exit = True
                    exit_reason = 'time_stop'
            elif MODE1_EXIT_MODE == 'ma10':
                if ind is not None and ind['close'] > ind['ma10']:
                    should_exit = True
                    exit_reason = 'take_profit'
                elif meta['hold_days'] >= MAX_HOLD_DAYS:
                    should_exit = True
                    exit_reason = 'time_stop'
            elif MODE1_EXIT_MODE == 'trend_ma20':
                # 一旦昨日收盘站上 MA(5) 且高于买入价，进入趋势跟踪状态（保本止损 + 破 MA20 离场）
                if ind is not None and ind['close'] > ind['ma5'] and ind['close'] > meta['entry_price']:
                    meta['trend_active'] = True

                if meta.get('trend_active', False):
                    if ind is not None and ind['close'] < ind['ma20']:
                        should_exit = True
                        exit_reason = 'take_profit'
                    elif (ind is not None and ind['close'] <= meta['entry_price']) or (
                        open_price is not None and open_price <= meta['entry_price']
                    ):
                        should_exit = True
                        exit_reason = 'breakeven'
                else:
                    if meta['hold_days'] >= MAX_HOLD_DAYS:
                        should_exit = True
                        exit_reason = 'time_stop'
        else:
            # 模式二：MA(5) 止盈 + 8日时间止损
            if ind is not None and ind['close'] > ind['ma5']:
                should_exit = True
                exit_reason = 'take_profit'
            elif meta['hold_days'] >= MAX_HOLD_DAYS:
                should_exit = True
                exit_reason = 'time_stop'

        if should_exit:
            if is_tradable(code, current_data, side='sell'):
                shares = pos.total_amount
                cost_basis = meta['cost_value']
                cash_before = context.portfolio.available_cash
                order_target_value(code, 0)
                cash_after = context.portfolio.available_cash
                proceeds = cash_after - cash_before
                if proceeds <= 0 and open_price is not None:
                    gross = shares * open_price * (1.0 - SLIPPAGE_RATE * 0.5)
                    comm = max(MIN_COMMISSION, gross * COMMISSION_RATE)
                    proceeds = gross - comm

                net_pnl = proceeds - cost_basis
                net_ret = (proceeds / cost_basis - 1.0) if cost_basis > 0 else 0.0
                is_win = net_pnl > 0

                if exit_reason == 'take_profit':
                    g.stats['take_profit_exits'] += 1
                elif exit_reason == 'breakeven':
                    g.stats['breakeven_exits'] += 1
                else:
                    g.stats['time_stop_exits'] += 1

                etf_stat = g.stats['per_etf'].get(code, None)
                if meta['mode'] == 1:
                    g.stats['mode1_closed'] += 1
                    g.stats['mode1_pnl'] += net_pnl
                    g.stats['mode1_ret_sum'] += net_ret
                    if exit_reason == 'take_profit':
                        g.stats['mode1_tp'] += 1
                    elif exit_reason == 'breakeven':
                        g.stats['mode1_be'] += 1
                    elif exit_reason == 'time_stop':
                        g.stats['mode1_ts'] += 1
                    if is_win:
                        g.stats['mode1_wins'] += 1
                    if etf_stat is not None:
                        etf_stat['m1_n'] += 1
                        etf_stat['m1_pnl'] += net_pnl
                        if is_win:
                            etf_stat['m1_w'] += 1
                else:
                    g.stats['mode2_closed'] += 1
                    g.stats['mode2_pnl'] += net_pnl
                    g.stats['mode2_ret_sum'] += net_ret
                    if exit_reason == 'take_profit':
                        g.stats['mode2_tp'] += 1
                    elif exit_reason == 'time_stop':
                        g.stats['mode2_ts'] += 1
                    if is_win:
                        g.stats['mode2_wins'] += 1
                    if etf_stat is not None:
                        etf_stat['m2_n'] += 1
                        etf_stat['m2_pnl'] += net_pnl
                        if is_win:
                            etf_stat['m2_w'] += 1

                del g.pos_meta[code]
                exited_today.add(code)
            else:
                meta['hold_days'] += 1
        else:
            meta['hold_days'] += 1

    # ------------------------------------------------------------------
    # 第二步：筛选双模入场信号
    # ------------------------------------------------------------------
    held_offensive = set(g.pos_meta.keys())
    free_slots = MAX_SLOTS - len(held_offensive)
    candidates = []

    if free_slots > 0:
        for code, ind in indicators.items():
            if code in held_offensive or code in exited_today:
                continue
            if not is_tradable(code, current_data, side='buy'):
                continue

            mode = None
            if ind['close'] > ind['ma120'] and ind['rsi2'] < MODE1_RSI_THRESHOLD:
                mode = 1
            elif MODE2_REQUIRE_STABILIZE:
                # 实验A：近3日出现过模式二极端恐慌，且昨日收阳止跌且尚未站上MA5
                if (
                    ind['close'] <= ind['ma120']
                    and ind['recent_mode2_panic']
                    and ind['is_bull_bar']
                    and ind['close'] <= ind['ma5']
                ):
                    mode = 2
            else:
                if (
                    ind['close'] <= ind['ma120']
                    and ind['zscore20'] < MODE2_ZSCORE_THRESHOLD
                    and ind['rsi2'] < MODE2_RSI_THRESHOLD
                ):
                    mode = 2

            if mode is not None:
                candidates.append((ind['rsi2'], ind['zscore20'], code, mode, ind))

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
            for bond_code in SAFE_HAVEN_ETFS:
                if shortfall <= 0:
                    break
                bpos = context.portfolio.positions.get(bond_code, None)
                if bpos is None or bpos.total_amount <= 0:
                    continue
                if not is_tradable(bond_code, current_data, side='sell'):
                    continue
                bond_val = bpos.value
                target_bond_val = max(0.0, bond_val - shortfall * 1.003)
                if target_bond_val < MIN_TRADE_VALUE:
                    target_bond_val = 0.0
                order_target_value(bond_code, target_bond_val)
                shortfall -= (bond_val - target_bond_val)

        for _, _, code, mode, ind in to_buy:
            avail = context.portfolio.available_cash
            buy_val = min(slot_value, avail * 0.998)
            if buy_val < MIN_TRADE_VALUE:
                continue
            cash_before = context.portfolio.available_cash
            order_target_value(code, buy_val)
            cash_after = context.portfolio.available_cash
            spent = cash_before - cash_after
            pos = context.portfolio.positions.get(code, None)
            if pos is not None and pos.total_amount > 0:
                entry_price = float(current_data[code].last_price)
                g.pos_meta[code] = {
                    'hold_days': 1,
                    'mode': mode,
                    'entry_price': entry_price,
                    'cost_value': spent if spent > 0 else pos.value,
                    'trend_active': False,
                }
                if mode == 1:
                    g.stats['mode1_entries'] += 1
                else:
                    g.stats['mode2_entries'] += 1

    # ------------------------------------------------------------------
    # 第四步：闲置资金停泊（当前 SAFE_HAVEN_ETFS=[] 时跳过）
    # ------------------------------------------------------------------
    safe_code = select_safe_haven(current_date, current_data)
    if safe_code is not None:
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
    m1_c = g.stats['mode1_closed']
    m2_c = g.stats['mode2_closed']
    m1_wr = 100.0 * g.stats['mode1_wins'] / m1_c if m1_c > 0 else 0.0
    m2_wr = 100.0 * g.stats['mode2_wins'] / m2_c if m2_c > 0 else 0.0
    m1_avg = 100.0 * g.stats['mode1_ret_sum'] / m1_c if m1_c > 0 else 0.0
    m2_avg = 100.0 * g.stats['mode2_ret_sum'] / m2_c if m2_c > 0 else 0.0

    lines = [
        '=== 策略交易统计 (SLOTS=%d | M2_STAB=%s | M1_EXIT=%s) ===' % (MAX_SLOTS, MODE2_REQUIRE_STABILIZE, MODE1_EXIT_MODE),
        '模式一(顺势急跌)入场: %d | 已平: %d(止盈%d/保本%d/时间止损%d) | 胜率: %.1f%% | 均收益: %.2f%% | 净盈亏: %.0f元'
        % (g.stats['mode1_entries'], m1_c, g.stats['mode1_tp'], g.stats['mode1_be'], g.stats['mode1_ts'], m1_wr, m1_avg, g.stats['mode1_pnl']),
        '模式二(熊市恐慌)入场: %d | 已平: %d(MA5止盈%d/时间止损%d) | 胜率: %.1f%% | 均收益: %.2f%% | 净盈亏: %.0f元'
        % (g.stats['mode2_entries'], m2_c, g.stats['mode2_tp'], g.stats['mode2_ts'], m2_wr, m2_avg, g.stats['mode2_pnl']),
        '--- 分ETF双模净盈亏(含滑点与佣金) ---',
    ]
    for c in OFFENSIVE_ETFS:
        s = g.stats['per_etf'][c]
        lines.append(
            '%s | 模式一: %d笔(%d胜) %.0f元 | 模式二: %d笔(%d胜) %.0f元 | 合计: %.0f元'
            % (c, s['m1_n'], s['m1_w'], s['m1_pnl'], s['m2_n'], s['m2_w'], s['m2_pnl'], s['m1_pnl'] + s['m2_pnl'])
        )
    log.info('\n'.join(lines))
