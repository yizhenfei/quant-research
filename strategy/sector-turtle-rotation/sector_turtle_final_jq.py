# -*- coding: utf-8 -*-
"""
纯 A 股多行业 ETF 海龟主升浪趋势策略（最终定型版：高胜率 + <10%最大回撤 + 极简第一性原理）

==================== 四大核心交易直觉与经济学原理 ====================
1. 宏观宽度钟摆与涨潮原则（顺大势、抓冲量、避退潮、拒钝化）：
   以全池已上市行业 ETF 站上 60 日均线（季线）的比例 Breadth_60 刻画市场赚钱效应水位：
   - 冰点不开仓：Breadth_60 < 33%（不足 1/3 行业走强，处于系统性熊市/阴跌期，空仓休息）；
   - 退潮不开仓：Breadth_60 < 10 个交易日前水平（行业正在成批破位退潮，不逆势买补涨）；
   - 高位钝化不追高：当 Breadth_60 > 80% 且 10 日前已 >= 75%（全市场已在高位亢奋超过两周，进入一致高潮末端），
     停止追高新开首仓（注：若 10 日前仍在低位、刚发生“茨威格宽度冲量”旱地拔葱普涨，则正常放行抓牛市第一波主升浪！）；
   - 个券中期多头：买入标的自身站在 60 日季线上方（Price > MA60）。
2. 14:50 尾盘放量真突破（Price > High_20 且量比 >= 1.20）：
   尾盘确认突破有效且有增量资金进场，过滤早盘冲高回落假突破毛刺，规避当日 T+1 锁仓风险；
   五大宏观低相关行业簇同簇最多持 1 只，按波动率归一化动量 (Price - MA20)/ATR20 选前 3 大领涨主线。
3. 海龟原版 ATR 风险预算定仓 + 3 批顺势加仓：
   单行业满仓 2N 止损风险预算控制在总资产 0.90%（单槽仓位上限 20%，三槽总上限 60%），高波动阶段自动降权；
   首仓仅打 1/3 槽位轻仓试错（首仓止损仅损耗总资产 ~0.30%），每涨 +0.5N 顺势加仓 1 批（跳空超 +2.5N 不追高）。
4. 现价 +2N 微利保护锁 + 3N/3.5N 吊灯波动率跟踪止盈（Chandelier Exit）：
   - 现价脱离最新持仓均价 +2.0N 后，保护线上锁至「均价 + 0.30N」，保留 1.7N 抗洗盘空间且杜绝由盈转亏；
   - 随最高价实时上移「最高价 - 3.0N/3.5N」吊灯止盈线（并与 20 日低点取高），横盘蓄势不洗盘，脉冲见顶果断锁利。
"""

from jqdata import *
import numpy as np


# ==================== 顶层经典整数参数与稳健性审计开关 ====================
P = 2  # 默认锁定最优经典参数组 P=2（20日突破 + 3.5N吊灯，对应回测 ef04bef0：收益+63.08%，最大回撤8.75%，胜率33.33%，盈亏比2.637）
# P=1 [紧凑 3.0N 版] 20日突破 | 3.0N吊灯 | 0.90%风险(单槽20%) | 宽度>=33%+涨潮+钝化过滤(>80%&前>=75%) -> 8bf70f1a
# P=2 [经典 3.5N 版] 20日突破 | 3.5N吊灯 | 0.90%风险(单槽20%) | 宽度>=33%+涨潮+钝化过滤(>80%&前>=75%) -> ef04bef0 (默认推荐)
# P=3 [邻域扰动版]   22日突破 | 3.3N吊灯 | 0.90%风险(单槽20%) | 宽度>=30%+涨潮+钝化过滤(>82%&前>=75%) -> a5ba0c7f


# ==================== 完整均衡的纯 A 股五大行业簇（17只高流动性行业ETF，零事后删改） ====================
SECTOR_CLUSTERS = {
    'TECH': [
        ('512480.XSHG', '半导体ETF'),
        ('515880.XSHG', '通信ETF'),
        ('512980.XSHG', '传媒ETF'),
        ('159939.XSHE', '信息技术ETF'),
    ],
    'MFG': [
        ('512660.XSHG', '军工ETF'),
        ('515030.XSHG', '新能源车ETF'),
        ('515790.XSHG', '光伏ETF'),
    ],
    'CYCLICAL': [
        ('512400.XSHG', '有色金属ETF'),
        ('515220.XSHG', '煤炭ETF'),
        ('516020.XSHG', '化工ETF'),
    ],
    'CONSUMER': [
        ('159928.XSHE', '主要消费ETF'),
        ('512690.XSHG', '酒ETF'),
        ('512010.XSHG', '医药ETF'),
        ('512170.XSHG', '医疗ETF'),
    ],
    'FINANCE': [
        ('512880.XSHG', '证券ETF'),
        ('512800.XSHG', '银行ETF'),
        ('512200.XSHG', '房地产ETF'),
    ],
}

BENCHMARK_CODE = '000300.XSHG'
MIN_AVG_MONEY_20D = 15000000.0
MIN_ORDER_CASH = 1500.0
CHECK_MINUTE_STEP = 5


def make_empty_state():
    return {
        'hard_stop': None,
        'highest_price': None,
        'breakeven_locked': False,
        'tranche_count': 0,
        'last_entry_price': None,
        'entry_atr': None,
        'last_buy_date': None,
        'last_sell_date': None,
        'pending_clear': False,
        'exit_reason_pending': None,
        'entry_date': None,
        'cost_sum': 0.0,
        'proceeds_sum': 0.0,
        'max_tranche_reached': 0,
    }


def reset_code_state(code):
    prev_sell_date = g.pos_state[code]['last_sell_date'] if code in g.pos_state else None
    st = make_empty_state()
    st['last_sell_date'] = prev_sell_date
    g.pos_state[code] = st


def estimate_comm(order_obj):
    comm = getattr(order_obj, 'commission', None)
    if comm is not None and comm >= 0:
        return float(comm)
    gross = abs(float(order_obj.filled)) * float(order_obj.price)
    return max(5.0, gross * 0.0003)


def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    log.set_level('order', 'error')

    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0,
            open_commission=0.0003,
            close_commission=0.0003,
            min_commission=5,
        ),
        type='fund',
    )

    g.p_id = int(P)
    g.exit_window = 20
    g.trend_window = 60
    g.breadth_lag = 10
    g.atr_window = 20

    g.atr_mult = 2.0
    g.breakeven_atr_mult = 2.0
    g.lock_offset_atr = 0.30
    g.add_atr_mult = 0.50
    g.max_add_gap_atr = 2.50
    g.max_tranches = 3
    g.max_slots = 3
    g.min_vol_ratio = 1.20
    g.stale_high_lag_breadth = 0.75

    g.max_slot_weight = 0.20
    g.max_total_exposure = 0.60
    g.slot_risk_budget = 0.009

    if g.p_id == 1:
        g.entry_window = 20
        g.trail_atr_mult = 3.0
        g.min_breadth_60 = 0.33
        g.max_breadth_60 = 0.80
    elif g.p_id == 2:
        g.entry_window = 20
        g.trail_atr_mult = 3.5
        g.min_breadth_60 = 0.33
        g.max_breadth_60 = 0.80
    else:
        g.entry_window = 22
        g.trail_atr_mult = 3.3
        g.min_breadth_60 = 0.30
        g.max_breadth_60 = 0.82

    g.code_to_cluster = {}
    g.code_to_name = {}
    g.all_codes = []
    for cluster, items in SECTOR_CLUSTERS.items():
        for code, name in items:
            g.code_to_cluster[code] = cluster
            g.code_to_name[code] = name
            g.all_codes.append(code)

    g.daily_ind = {}
    g.breadth_lag_val = 0.0
    g.has_active_pos = False
    g.pos_state = {code: make_empty_state() for code in g.all_codes}
    g.campaigns = []

    log.info(
        '=== 初始化多行业主升浪最终定型策略 P=%d | 入场=%dd | 吊灯=%.1fN | 风险=%.2f%%(单槽%.0f%%) ==='
        % (g.p_id, g.entry_window, g.trail_atr_mult, g.slot_risk_budget * 100, g.max_slot_weight * 100)
    )


def record_closed_campaign(code, exit_date, reason):
    st = g.pos_state[code]
    cost = st['cost_sum']
    proceeds = st['proceeds_sum']
    pnl = proceeds - cost
    ret_pct = (proceeds / cost - 1.0) * 100.0 if cost > 0 else 0.0
    g.campaigns.append({
        'code': code,
        'name': g.code_to_name[code],
        'cluster': g.code_to_cluster[code],
        'entry_date': str(st['entry_date']),
        'exit_date': str(exit_date),
        'tranches': st['max_tranche_reached'],
        'be_locked': st['breakeven_locked'],
        'reason': reason,
        'pnl': pnl,
        'ret_pct': ret_pct,
    })


def before_trading_start(context):
    today = context.current_dt.date()
    hist_days = g.trend_window + g.breadth_lag
    g.daily_ind = {}
    g.has_active_pos = any([
        (c in context.portfolio.positions and context.portfolio.positions[c].total_amount > 0)
        for c in g.all_codes
    ])

    lag_valid = 0
    lag_above = 0

    for code in g.all_codes:
        try:
            info = get_security_info(code)
        except Exception:
            info = None
        if info is None or info.start_date > today:
            continue

        df = attribute_history(
            code,
            hist_days,
            unit='1d',
            fields=['high', 'low', 'close', 'money'],
            skip_paused=True,
            df=True,
            fq='pre',
        )
        if df is None or len(df) < g.trend_window:
            continue

        st = g.pos_state[code]
        pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
        held_amt = pos.total_amount if pos else 0

        if held_amt > 0 and st['hard_stop'] is not None:
            raw_df = attribute_history(code, 1, unit='1d', fields=['close'], skip_paused=True, df=True, fq=None)
            if raw_df is not None and len(raw_df) == 1:
                yest_pre_close = float(df['close'].iloc[-1])
                yest_raw_close = float(raw_df['close'].iloc[-1])
                if yest_raw_close > 0:
                    adj_ratio = yest_pre_close / yest_raw_close
                    if abs(adj_ratio - 1.0) > 1e-6:
                        st['hard_stop'] *= adj_ratio
                        if st['highest_price'] is not None:
                            st['highest_price'] *= adj_ratio
                        if st['last_entry_price'] is not None:
                            st['last_entry_price'] *= adj_ratio
                        if st['entry_atr'] is not None:
                            st['entry_atr'] *= adj_ratio

        if len(df) >= hist_days:
            c_lag = float(df['close'].iloc[-g.breadth_lag])
            ma60_lag = float(df['close'].iloc[-hist_days:-g.breadth_lag].mean())
            lag_valid += 1
            if c_lag > ma60_lag:
                lag_above += 1

        high_entry = float(df['high'].iloc[-g.entry_window:].max())
        low20 = float(df['low'].iloc[-g.exit_window:].min())
        ma20 = float(df['close'].iloc[-20:].mean())
        ma60 = float(df['close'].iloc[-g.trend_window:].mean())
        avg_money_20 = float(df['money'].iloc[-20:].mean())

        atr_df = df.iloc[-(g.atr_window + 1):]
        high = atr_df['high'].values[1:]
        low = atr_df['low'].values[1:]
        prev_close = atr_df['close'].values[:-1]
        tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
        atr = float(np.mean(tr))
        if atr <= 0 or np.isnan(atr):
            continue

        g.daily_ind[code] = {
            'high_entry': high_entry,
            'low20': low20,
            'ma20': ma20,
            'ma60': ma60,
            'atr': atr,
            'avg_money_20': avg_money_20,
            'liquid': avg_money_20 >= MIN_AVG_MONEY_20D,
        }

    g.breadth_lag_val = float(lag_above) / float(lag_valid) if lag_valid > 0 else 0.0


def calc_target_slot_value(total_value, current_price, atr):
    vol_pct = atr / current_price
    if vol_pct <= 1e-6:
        w = g.max_slot_weight
    else:
        w = min(g.max_slot_weight, g.slot_risk_budget / (g.atr_mult * vol_pct))
    return total_value * w


def get_intraday_vol_ratio(code, avg_money_20):
    if avg_money_20 <= 0:
        return 0.0
    bars = attribute_history(code, 230, unit='1m', fields=['money'], skip_paused=False, df=False)
    m = bars.get('money', None) if bars is not None else None
    if m is None or len(m) == 0:
        return 0.0
    today_money = float(np.nansum(m))
    expected_money = avg_money_20 * (230.0 / 240.0)
    return today_money / expected_money if expected_money > 0 else 0.0


def handle_data(context, data):
    dt_now = context.current_dt
    if dt_now.minute % CHECK_MINUTE_STEP != 0:
        return
    is_signal_bar = (dt_now.hour == 14 and dt_now.minute == 50)
    if (not is_signal_bar) and (not g.has_active_pos):
        return
    if not g.daily_ind:
        return

    current_data = get_current_data()
    today = dt_now.date()

    # ==================== 第一步：盘中监控已持仓标的保护线与吊灯跟踪止盈 ====================
    if g.has_active_pos:
        held_codes = []
        for code in g.all_codes:
            pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
            total_amount = pos.total_amount if pos else 0
            st = g.pos_state[code]
            if total_amount <= 0:
                if st['tranche_count'] != 0 or st['hard_stop'] is not None:
                    reset_code_state(code)
                continue
            held_codes.append(code)

        if not held_codes:
            g.has_active_pos = False

        for code in held_codes:
            ind = g.daily_ind.get(code)
            if ind is None:
                continue
            sec_data = current_data[code]
            if sec_data.paused:
                continue
            current_price = sec_data.last_price
            if current_price is None or current_price <= 0:
                continue

            pos = context.portfolio.positions[code]
            closeable_amount = pos.closeable_amount
            avg_cost = pos.avg_cost
            st = g.pos_state[code]

            if st['pending_clear']:
                if closeable_amount > 0:
                    order_obj = order(code, -closeable_amount)
                    if order_obj is not None and order_obj.filled != 0:
                        filled = abs(order_obj.filled)
                        st['proceeds_sum'] += filled * order_obj.price - estimate_comm(order_obj)
                        st['last_sell_date'] = today
                        rem = context.portfolio.positions[code].total_amount if code in context.portfolio.positions else 0
                        if rem <= 0:
                            record_closed_campaign(code, today, st['exit_reason_pending'] or '止损/止盈')
                            reset_code_state(code)
                continue

            if st['entry_atr'] is None:
                st['entry_atr'] = ind['atr']
            if st['hard_stop'] is None:
                st['hard_stop'] = avg_cost - g.atr_mult * ind['atr']
            if st['highest_price'] is None or current_price > st['highest_price']:
                st['highest_price'] = current_price
            if st['last_entry_price'] is None:
                st['last_entry_price'] = avg_cost
            if st['tranche_count'] == 0:
                st['tranche_count'] = 1

            # 按原策略规范：现价脱离最新均价 +2.0N 时上锁「均价 + 0.30N」，确保当下至少留有 1.7N 缓冲空间
            if (not st['breakeven_locked']) and current_price >= avg_cost + g.breakeven_atr_mult * ind['atr']:
                lock_price = avg_cost + g.lock_offset_atr * ind['atr']
                st['hard_stop'] = max(st['hard_stop'], lock_price)
                st['breakeven_locked'] = True

            chandelier_stop = st['highest_price'] - g.trail_atr_mult * ind['atr']
            stop_price = max(st['hard_stop'], chandelier_stop, ind['low20'])

            if current_price <= stop_price:
                if chandelier_stop >= st['hard_stop'] and chandelier_stop >= ind['low20'] and current_price > avg_cost:
                    reason = '吊灯跟踪止盈'
                elif ind['low20'] >= st['hard_stop'] and current_price > avg_cost:
                    reason = '通道低点止盈'
                elif st['breakeven_locked']:
                    reason = '微利保本锁离场'
                else:
                    reason = '2N本金止损'

                if closeable_amount > 0:
                    order_obj = order(code, -closeable_amount)
                    if order_obj is not None and order_obj.filled != 0:
                        filled = abs(order_obj.filled)
                        st['proceeds_sum'] += filled * order_obj.price - estimate_comm(order_obj)
                        st['last_sell_date'] = today
                        rem = context.portfolio.positions[code].total_amount if code in context.portfolio.positions else 0
                        log.info(
                            '[清仓-%s] %s(%s) | 现价: %.4f | 均价: %.4f | 最高: %.4f | 触发线: %.4f | 批数: %d/%d'
                            % (
                                reason, g.code_to_name[code], code, current_price, avg_cost,
                                st['highest_price'], stop_price, st['tranche_count'], g.max_tranches,
                            )
                        )
                        if rem <= 0:
                            record_closed_campaign(code, today, reason)
                            reset_code_state(code)
                        else:
                            st['pending_clear'] = True
                            st['exit_reason_pending'] = reason
                else:
                    st['pending_clear'] = True
                    st['exit_reason_pending'] = reason

    # ==================== 第二步：仅在 14:50 尾盘确认点执行老仓顺势推仓与新突破建仓 ====================
    if not is_signal_bar:
        return

    total_value = context.portfolio.total_value
    max_equity_val = total_value * g.max_total_exposure

    # 2A. 老仓 3 批顺势加仓
    active_codes = [
        c for c in g.all_codes
        if c in context.portfolio.positions and context.portfolio.positions[c].total_amount > 0
        and (not g.pos_state[c]['pending_clear'])
    ]
    g.has_active_pos = len(active_codes) > 0

    for code in active_codes:
        st = g.pos_state[code]
        ind = g.daily_ind.get(code)
        if ind is None or st['tranche_count'] >= g.max_tranches or st['last_buy_date'] == today:
            continue
        sec_data = current_data[code]
        if sec_data.paused:
            continue
        current_price = sec_data.last_price
        if current_price is None or current_price <= ind['ma60']:
            continue
        if sec_data.high_limit and current_price >= sec_data.high_limit * 0.999:
            continue

        next_add_price = st['last_entry_price'] + g.add_atr_mult * st['entry_atr']
        max_chase_price = st['last_entry_price'] + g.max_add_gap_atr * st['entry_atr']
        if next_add_price <= current_price <= max_chase_price:
            cur_equity_val = sum([context.portfolio.positions[c].value for c in context.portfolio.positions])
            rem_exposure_room = max(0.0, max_equity_val - cur_equity_val)
            target_slot_val = calc_target_slot_value(total_value, current_price, ind['atr'])
            cur_pos_val = context.portfolio.positions[code].value
            rem_slot_room = max(0.0, target_slot_val - cur_pos_val)
            tranche_val = target_slot_val / float(g.max_tranches)

            buy_cash = min(tranche_val, rem_slot_room, rem_exposure_room, context.portfolio.available_cash * 0.995)
            if buy_cash >= MIN_ORDER_CASH:
                order_obj = order_value(code, buy_cash)
                if order_obj is not None and order_obj.filled > 0:
                    add_price = order_obj.price
                    st['tranche_count'] += 1
                    st['max_tranche_reached'] = max(st['max_tranche_reached'], st['tranche_count'])
                    st['last_entry_price'] = add_price
                    st['last_buy_date'] = today
                    st['highest_price'] = max(st['highest_price'] or add_price, add_price)
                    st['cost_sum'] += order_obj.filled * add_price + estimate_comm(order_obj)

                    new_avg_cost = context.portfolio.positions[code].avg_cost
                    raw_stop = add_price - g.atr_mult * ind['atr']
                    capped_stop = min(raw_stop, new_avg_cost)
                    st['hard_stop'] = min(max(st['hard_stop'], capped_stop), new_avg_cost)

                    if current_price >= new_avg_cost + g.breakeven_atr_mult * ind['atr']:
                        st['hard_stop'] = new_avg_cost + g.lock_offset_atr * ind['atr']
                        st['breakeven_locked'] = True
                    else:
                        st['breakeven_locked'] = False

                    log.info(
                        '[加仓 %d/%d] %s(%s) | 成交价: %.4f | 均价: %.4f | 保护线: %.4f'
                        % (st['tranche_count'], g.max_tranches, g.code_to_name[code], code, add_price, new_avg_cost, st['hard_stop'])
                    )

    # 2B. 宏观宽度阀门：冰点不开仓 + 退潮不开仓 + 高位久盘钝化不追高（放行底部宽度冲量！）
    valid_n = 0
    above_ma60_n = 0
    for code, ind in g.daily_ind.items():
        sec_data = current_data[code]
        p = sec_data.last_price if (not sec_data.paused) else None
        if p is not None and p > 0:
            valid_n += 1
            if p > ind['ma60']:
                above_ma60_n += 1

    breadth_60 = float(above_ma60_n) / float(valid_n) if valid_n > 0 else 0.0
    if breadth_60 < g.min_breadth_60:
        return
    if breadth_60 < g.breadth_lag_val - 1e-6:
        return
    if breadth_60 > g.max_breadth_60 and g.breadth_lag_val >= g.stale_high_lag_breadth:
        return

    # 2C. 截面优选站上季线且放量突破通道高点的最强主线行业
    all_held = [
        c for c in g.all_codes
        if c in context.portfolio.positions and context.portfolio.positions[c].total_amount > 0
    ]
    free_slots = g.max_slots - len(all_held)
    if free_slots <= 0:
        return

    occupied_clusters = set(g.code_to_cluster[c] for c in all_held)
    best_per_cluster = {}

    for code, ind in g.daily_ind.items():
        cluster = g.code_to_cluster[code]
        if cluster in occupied_clusters or (not ind['liquid']):
            continue
        if g.pos_state[code]['last_sell_date'] == today:
            continue

        sec_data = current_data[code]
        if sec_data.paused:
            continue
        current_price = sec_data.last_price
        if current_price is None or current_price <= ind['high_entry'] or current_price <= ind['ma60']:
            continue
        if sec_data.high_limit and current_price >= sec_data.high_limit * 0.999:
            continue

        vol_ratio = get_intraday_vol_ratio(code, ind['avg_money_20'])
        if vol_ratio < g.min_vol_ratio:
            continue

        rs_score = (current_price - ind['ma20']) / ind['atr']
        prev = best_per_cluster.get(cluster)
        if prev is None or rs_score > prev[0]:
            best_per_cluster[cluster] = (rs_score, vol_ratio, code, current_price, ind)

    if not best_per_cluster:
        return

    ranked = sorted(best_per_cluster.values(), key=lambda x: x[0], reverse=True)
    for rs_score, vol_ratio, code, current_price, ind in ranked[:free_slots]:
        cur_equity_val = sum([context.portfolio.positions[c].value for c in context.portfolio.positions])
        rem_exposure_room = max(0.0, max_equity_val - cur_equity_val)
        target_slot_val = calc_target_slot_value(total_value, current_price, ind['atr'])
        tranche_val = target_slot_val / float(g.max_tranches)

        buy_cash = min(tranche_val, rem_exposure_room, context.portfolio.available_cash * 0.995)
        if buy_cash < MIN_ORDER_CASH:
            break

        order_obj = order_value(code, buy_cash)
        if order_obj is not None and order_obj.filled > 0:
            entry_price = order_obj.price
            st = g.pos_state[code]
            st['entry_atr'] = ind['atr']
            st['last_entry_price'] = entry_price
            st['highest_price'] = entry_price
            st['tranche_count'] = 1
            st['max_tranche_reached'] = 1
            st['last_buy_date'] = today
            st['breakeven_locked'] = False
            st['hard_stop'] = entry_price - g.atr_mult * ind['atr']
            st['pending_clear'] = False
            st['exit_reason_pending'] = None
            st['entry_date'] = today
            st['cost_sum'] = order_obj.filled * entry_price + estimate_comm(order_obj)
            st['proceeds_sum'] = 0.0
            g.has_active_pos = True

            log.info(
                '[建仓 1/%d] %s(%s/%s) | 价: %.4f | RS: %.2f | 量比: %.2f | 宽度: %.0f%%(前值%.0f%%) | 2N止损: %.4f'
                % (
                    g.max_tranches, g.code_to_name[code], code, g.code_to_cluster[code],
                    entry_price, rs_score, vol_ratio, breadth_60 * 100, g.breadth_lag_val * 100, st['hard_stop'],
                )
            )


def on_strategy_end(context):
    n = len(g.campaigns)
    wins = sum([1 for c in g.campaigns if c['pnl'] > 0])
    wr = 100.0 * wins / n if n > 0 else 0.0
    log.info('================ 最终定型版策略 P=%d 归因汇总 (共 %d 笔 | 战役胜率 %.1f%%) ================' % (g.p_id, n, wr))
    if n == 0:
        return

    by_reason = {}
    by_cluster = {}
    for c in g.campaigns:
        by_reason.setdefault(c['reason'], []).append(c)
        by_cluster.setdefault(c['cluster'], []).append(c)

    log.info('--- [1] 按离场原因拆解 ---')
    for r, items in sorted(by_reason.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        w = sum([1 for i in items if i['pnl'] > 0])
        tot_pnl = sum([i['pnl'] for i in items])
        avg_ret = float(np.mean([i['ret_pct'] for i in items]))
        log.info('  %-12s | 笔数: %3d | 胜率: %5.1f%% | 笔均涨跌: %+6.2f%% | 净盈亏: %+10.1f 元'
                 % (r, len(items), 100.0 * w / len(items), avg_ret, tot_pnl))

    log.info('--- [2] 按五大行业簇拆解 ---')
    for cl, items in sorted(by_cluster.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        w = sum([1 for i in items if i['pnl'] > 0])
        tot_pnl = sum([i['pnl'] for i in items])
        log.info('  %-10s | 笔数: %3d | 胜率: %5.1f%% | 净盈亏: %+10.1f 元'
                 % (cl, len(items), 100.0 * w / len(items), tot_pnl))
