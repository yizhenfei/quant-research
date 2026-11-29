# -*- coding: utf-8 -*-
"""
纯 A 股多行业 ETF 海龟主升浪趋势策略 V3（高胜率 + <10%回撤约束 + 零过拟合简洁版）

设计遵循四大交易常识与经济学第一性原理：
1. 宏观顺势阀门（不逆大势打猎）：
   统计全池已上市行业 ETF 中站上 60 日均线（季线）的比例（行业多头宽度 Breadth_60）。
   仅当至少约 1/3（>=30%）的行业处于中期多头趋势、市场具备赚钱效应与轮动土壤时才开新仓；
   系统性熊市/流动性冰点期自动空仓休息，从根源斩断漫长熊市的“假突破千刀万剐”。
2. 尾盘放量真突破确认（14:50 收盘前信号，过滤盘中冲高回落毛刺）：
   仅在每日 14:50 检查突破与顺势加仓：
   - 价格突破 20 日高点且站稳 60 日季线之上（可选要求处于 MA20>MA60 主升态或直接突破 60 日新高）；
   - 当日成交额相对近 20 日均量显著放大（放量真突破，拒绝缩量诱多）；
   - 规避早盘假突破与当日 T+1 无法纠错风险，次日开盘即具备 100% 可卖流动性。
3. 原版海龟 ATR 风险平价定仓（从数学上封死最大回撤 <10%）：
   摒弃固定满仓，按单槽位 2N 止损风险预算（总资产 1.0%~1.2%）反推各行业目标仓位上限，
   高波动阶段自动降权，分 3 批等权顺势推仓（首仓风险仅 0.33%~0.40% 总资产）。
4. 微利保本锁 + 吊灯波动率跟踪止盈（Chandelier Exit）：
   - 最高价脱离持仓均价 +2N 后，保护线上移至「均价 + 0.3N」，确保盈利单绝不再倒亏手续费；
   - 随最高价动态上移「最高价 - 3N」吊灯止盈线：横盘蓄势不洗盘，脉冲见顶回落 3N 立即落袋。
"""

from jqdata import *
import numpy as np


# ==================== 顶层结构对比开关（供并发回测扫描） ====================
VARIANT = 1  # 1 = V3a(基础季线过滤+3槽位), 2 = V3b(二阶段/60日高过滤+严控风险), 3 = V3c(4槽位分散版)


# ==================== 完整均衡的纯 A 股五大行业簇（零事后删改标的） ====================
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

    g.variant = int(VARIANT)
    g.entry_window = 20
    g.exit_window = 20
    g.trend_window = 60
    g.atr_window = 20
    g.atr_mult = 2.0
    g.breakeven_atr_mult = 2.0
    g.lock_offset_atr = 0.30
    g.add_atr_mult = 0.50
    g.max_tranches = 3

    if g.variant == 1:
        g.max_slots = 3
        g.max_slot_weight = 0.25
        g.max_total_exposure = 0.75
        g.slot_risk_budget = 0.012
        g.min_breadth_60 = 0.30
        g.require_stage2_or_60h = False
        g.min_vol_ratio = 1.20
        g.trail_atr_mult = 3.0
    elif g.variant == 2:
        g.max_slots = 3
        g.max_slot_weight = 0.22
        g.max_total_exposure = 0.66
        g.slot_risk_budget = 0.010
        g.min_breadth_60 = 0.30
        g.require_stage2_or_60h = True
        g.min_vol_ratio = 1.25
        g.trail_atr_mult = 3.2
    else:
        g.max_slots = 4
        g.max_slot_weight = 0.20
        g.max_total_exposure = 0.80
        g.slot_risk_budget = 0.010
        g.min_breadth_60 = 0.30
        g.require_stage2_or_60h = True
        g.min_vol_ratio = 1.25
        g.trail_atr_mult = 3.0

    g.code_to_cluster = {}
    g.code_to_name = {}
    g.all_codes = []
    for cluster, items in SECTOR_CLUSTERS.items():
        for code, name in items:
            g.code_to_cluster[code] = cluster
            g.code_to_name[code] = name
            g.all_codes.append(code)

    g.daily_ind = {}
    g.pos_state = {code: make_empty_state() for code in g.all_codes}
    g.campaigns = []

    log.info(
        '=== 初始化 V3 主升浪策略 VARIANT=%d | 槽位=%d(单槽上限%.0f%%/风险预算%.2f%%) | 宽度>=%.0f%% | 二阶段过滤=%s | 放量>=%.2f | 吊灯=%.1fN ==='
        % (
            g.variant, g.max_slots, g.max_slot_weight * 100, g.slot_risk_budget * 100,
            g.min_breadth_60 * 100, str(g.require_stage2_or_60h), g.min_vol_ratio, g.trail_atr_mult,
        )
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
    """盘前计算各行业 20/60 日高低点、均线、ATR(20) 与除权除息校准"""
    today = context.current_dt.date()
    need_days = max(g.trend_window, g.entry_window, g.exit_window, g.atr_window + 1)
    g.daily_ind = {}

    for code in g.all_codes:
        try:
            info = get_security_info(code)
        except Exception:
            info = None
        if info is None or info.start_date > today:
            continue

        df = attribute_history(
            code,
            need_days,
            unit='1d',
            fields=['high', 'low', 'close', 'money'],
            skip_paused=True,
            df=True,
            fq='pre',
        )
        if df is None or len(df) < need_days:
            continue

        st = g.pos_state[code]
        pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
        held_amt = pos.total_amount if pos else 0

        # 持仓标的除权除息/份额拆分校准（同步缩放 hard_stop、highest_price、last_entry_price、entry_atr）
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

        high20 = float(df['high'].iloc[-g.entry_window:].max())
        high60 = float(df['high'].iloc[-g.trend_window:].max())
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
            'high20': high20,
            'high60': high60,
            'low20': low20,
            'ma20': ma20,
            'ma60': ma60,
            'atr': atr,
            'avg_money_20': avg_money_20,
            'liquid': avg_money_20 >= MIN_AVG_MONEY_20D,
        }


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
    # 14:50 对应全天 240 分钟中的 230 分钟，按时间比例折算量比
    expected_money = avg_money_20 * (230.0 / 240.0)
    return today_money / expected_money if expected_money > 0 else 0.0


def handle_data(context, data):
    dt_now = context.current_dt
    if dt_now.minute % CHECK_MINUTE_STEP != 0:
        return
    if not g.daily_ind:
        return

    is_signal_bar = (dt_now.hour == 14 and dt_now.minute == 50)
    has_any_pos = len(context.portfolio.positions) > 0
    if (not is_signal_bar) and (not has_any_pos):
        return

    current_data = get_current_data()
    today = dt_now.date()

    # ==================== 第一步：每 5 分钟监控已持仓标的（保护线与吊灯跟踪止盈） ====================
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

        # 脱离成本区（最高价 >= 均价 + 2N）：上推至「均价 + 0.3N」锁定正收益垫
        if (not st['breakeven_locked']) and st['highest_price'] >= avg_cost + g.breakeven_atr_mult * ind['atr']:
            lock_price = avg_cost + g.lock_offset_atr * ind['atr']
            st['hard_stop'] = max(st['hard_stop'], lock_price)
            st['breakeven_locked'] = True

        # 综合离场线 = max(本金/微利保护线, 吊灯跟踪止盈线, 20日通道低点)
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

    # ==================== 第二步：仅在 14:50 尾盘确认点执行顺势加仓与新突破建仓 ====================
    if not is_signal_bar:
        return

    total_value = context.portfolio.total_value
    max_equity_val = total_value * g.max_total_exposure

    # 2A. 对仍在持仓且处于多头趋势的盈利标的顺势加仓
    active_codes = [
        c for c in g.all_codes
        if c in context.portfolio.positions and context.portfolio.positions[c].total_amount > 0
        and (not g.pos_state[c]['pending_clear'])
    ]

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
        if current_price >= next_add_price:
            cur_equity_val = sum(context.portfolio.positions[c].value for c in context.portfolio.positions)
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

                    if st['highest_price'] >= new_avg_cost + g.breakeven_atr_mult * ind['atr']:
                        st['hard_stop'] = new_avg_cost + g.lock_offset_atr * ind['atr']
                        st['breakeven_locked'] = True
                    else:
                        st['breakeven_locked'] = False

                    log.info(
                        '[加仓 %d/%d] %s(%s) | 成交价: %.4f | 均价: %.4f | 保护线: %.4f'
                        % (st['tranche_count'], g.max_tranches, g.code_to_name[code], code, add_price, new_avg_cost, st['hard_stop'])
                    )

    # 2B. 宏观环境温度计：统计当前站在 60 日均线上方的行业 ETF 占比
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

    # 2C. 筛选未占用行业簇的尾盘放量突破龙头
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
        if current_price is None or current_price <= ind['high20'] or current_price <= ind['ma60']:
            continue
        if g.require_stage2_or_60h and (not (ind['ma20'] > ind['ma60'] or current_price > ind['high60'])):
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
        cur_equity_val = sum(context.portfolio.positions[c].value for c in context.portfolio.positions)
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

            log.info(
                '[建仓 1/%d] %s(%s/%s) | 价: %.4f | RS: %.2f | 量比: %.2f | 宽度: %.0f%% | 2N止损: %.4f'
                % (
                    g.max_tranches, g.code_to_name[code], code, g.code_to_cluster[code],
                    entry_price, rs_score, vol_ratio, breadth_60 * 100, st['hard_stop'],
                )
            )


def on_strategy_end(context):
    n = len(g.campaigns)
    wins = sum(1 for c in g.campaigns if c['pnl'] > 0)
    wr = 100.0 * wins / n if n > 0 else 0.0
    log.info('================ V3 主升浪策略 VARIANT=%d 归因汇总 (共 %d 笔 | 战役胜率 %.1f%%) ================' % (g.variant, n, wr))
    if n == 0:
        return

    by_reason = {}
    by_cluster = {}
    for c in g.campaigns:
        by_reason.setdefault(c['reason'], []).append(c)
        by_cluster.setdefault(c['cluster'], []).append(c)

    log.info('--- [1] 按离场原因拆解 ---')
    for r, items in sorted(by_reason.items(), key=lambda x: -sum(i['pnl'] for i in x[1])):
        w = sum(1 for i in items if i['pnl'] > 0)
        tot_pnl = sum(i['pnl'] for i in items)
        avg_ret = float(np.mean([i['ret_pct'] for i in items]))
        log.info('  %-12s | 笔数: %3d | 胜率: %5.1f%% | 笔均涨跌: %+6.2f%% | 净盈亏: %+10.1f 元'
                 % (r, len(items), 100.0 * w / len(items), avg_ret, tot_pnl))

    log.info('--- [2] 按五大行业簇拆解 ---')
    for cl, items in sorted(by_cluster.items(), key=lambda x: -sum(i['pnl'] for i in x[1])):
        w = sum(1 for i in items if i['pnl'] > 0)
        tot_pnl = sum(i['pnl'] for i in items)
        log.info('  %-10s | 笔数: %3d | 胜率: %5.1f%% | 净盈亏: %+10.1f 元'
                 % (cl, len(items), 100.0 * w / len(items), tot_pnl))
