# -*- coding: utf-8 -*-
"""
纯 A 股多行业 ETF 海龟主升浪趋势策略 V4（高胜率 + <10%最大回撤 + 极简第一性原理版）

核心四条常识规则（无复杂魔法参数、无事后剔除行业）：
1. 顺大势、避高潮（宏观气候温度计）：
   - 市场分歧启动：全池行业站上季线（MA60）比例 >= 33% 时才允许开新仓（避开系统性熊市冰点）；
   - 个券牛熊分界：买入标的自身必须同时站上季线（MA60）与半年线（MA120），拒绝熊市反弹飞刀；
   - （MODE 2/3 验证）全市场过热保护：当 >85% 的行业全部已在季线上方一致亢奋时，不再追高开补涨新仓，仅持有老仓让主升浪奔跑。
2. 尾盘放量真突破（14:50 收盘确认）：
   每日 14:50 检查突破 20 日高点且量比 >= 1.25，规避盘中冲高回落假突破毛刺与当日 T+1 锁仓风险；
   同行业簇最多持 1 只，跨簇按波动率归一化动量 (Price - MA20)/ATR20 选前 3 大主线行业。
3. 海龟原版 ATR 风险预算定仓 + 3 批顺势推仓：
   按单槽位 2N 止损风险预算反推仓位上限，分 3 批等权顺势加仓（每涨 +0.5N 加 1 批，跳空超 +2.5N 不追高）。
4. 首仓锚定 +2N 微利锁 + 3N 吊灯波动率止盈：
   - 一旦最高价较首仓买入价上涨满 +2N（且高于最新持仓均价 +0.8N），保护线立即锁在「最新均价 + 0.25N」，
     绝不因顺势加仓抬高均价而让已脱离成本区的盈利战役倒亏出局；
   - 随最高价实时上移「最高价 - 3N」吊灯止盈线，慢牛整理不洗盘，暴力脉冲见顶回落 3N 果断落袋。
"""

from jqdata import *
import numpy as np


# ==================== 顶层控制变量开关 ====================
MODE = 1  # 1 = 基础MA120+首仓2N锁(0.9%风险), 2 = 叠加过热不追高(<=85%), 3 = 叠加过热不追高+积极仓位(1.1%风险/75%上限)


# ==================== 完整均衡的纯 A 股五大行业簇（17只代表ETF，零事后删改） ====================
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
        'first_entry_price': None,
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

    g.mode = int(MODE)
    g.entry_window = 20
    g.exit_window = 20
    g.ma_mid_window = 60
    g.ma_long_window = 120
    g.atr_window = 20

    g.atr_mult = 2.0
    g.breakeven_atr_mult = 2.0
    g.lock_offset_atr = 0.25
    g.trail_atr_mult = 3.0
    g.add_atr_mult = 0.50
    g.max_add_gap_atr = 2.50
    g.max_tranches = 3
    g.max_slots = 3
    g.min_breadth_60 = 0.33
    g.min_vol_ratio = 1.25

    if g.mode == 1:
        g.max_breadth_60 = 1.01
        g.max_slot_weight = 0.22
        g.max_total_exposure = 0.66
        g.slot_risk_budget = 0.009
    elif g.mode == 2:
        g.max_breadth_60 = 0.85
        g.max_slot_weight = 0.22
        g.max_total_exposure = 0.66
        g.slot_risk_budget = 0.009
    else:
        g.max_breadth_60 = 0.85
        g.max_slot_weight = 0.25
        g.max_total_exposure = 0.75
        g.slot_risk_budget = 0.011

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
        '=== 初始化 V4 主升浪策略 MODE=%d | 宽度区间=[%.0f%%, %.0f%%] | 单槽上限=%.0f%%/风险=%.2f%% ==='
        % (g.mode, g.min_breadth_60 * 100, min(1.0, g.max_breadth_60) * 100, g.max_slot_weight * 100, g.slot_risk_budget * 100)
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
    """盘前计算各行业 20日通道、MA60/MA120 牛熊均线、ATR(20) 与除权除息校准"""
    today = context.current_dt.date()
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
            g.ma_long_window,
            unit='1d',
            fields=['high', 'low', 'close', 'money'],
            skip_paused=True,
            df=True,
            fq='pre',
        )
        # 新上市满 60 个交易日即可参与，满 120 日采用完整半年线
        if df is None or len(df) < g.ma_mid_window:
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
                        if st['first_entry_price'] is not None:
                            st['first_entry_price'] *= adj_ratio
                        if st['highest_price'] is not None:
                            st['highest_price'] *= adj_ratio
                        if st['last_entry_price'] is not None:
                            st['last_entry_price'] *= adj_ratio
                        if st['entry_atr'] is not None:
                            st['entry_atr'] *= adj_ratio

        high20 = float(df['high'].iloc[-g.entry_window:].max())
        low20 = float(df['low'].iloc[-g.exit_window:].min())
        ma20 = float(df['close'].iloc[-20:].mean())
        ma60 = float(df['close'].iloc[-g.ma_mid_window:].mean())
        ma120 = float(df['close'].mean())  # 若满120日即为标准MA120，60~119日为上市以来长期均线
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
            'low20': low20,
            'ma20': ma20,
            'ma60': ma60,
            'ma120': ma120,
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
    expected_money = avg_money_20 * (230.0 / 240.0)
    return today_money / expected_money if expected_money > 0 else 0.0


def check_and_apply_profit_lock(st, avg_cost, atr):
    """首仓锚定 +2N 微利保护锁：最高价较首仓涨满 +2N 且较当前均价浮盈 >= +0.8N 时，锁死在均价 + 0.25N"""
    first_p = st['first_entry_price'] if st['first_entry_price'] is not None else avg_cost
    base_atr = st['entry_atr'] if st['entry_atr'] is not None else atr
    if (
        st['highest_price'] is not None
        and st['highest_price'] >= first_p + g.breakeven_atr_mult * base_atr
        and st['highest_price'] >= avg_cost + 0.8 * atr
    ):
        lock_price = avg_cost + g.lock_offset_atr * atr
        st['hard_stop'] = max(st['hard_stop'], lock_price)
        st['breakeven_locked'] = True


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
        if st['first_entry_price'] is None:
            st['first_entry_price'] = avg_cost
        if st['hard_stop'] is None:
            st['hard_stop'] = avg_cost - g.atr_mult * ind['atr']
        if st['highest_price'] is None or current_price > st['highest_price']:
            st['highest_price'] = current_price
        if st['last_entry_price'] is None:
            st['last_entry_price'] = avg_cost
        if st['tranche_count'] == 0:
            st['tranche_count'] = 1

        check_and_apply_profit_lock(st, avg_cost, ind['atr'])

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

    # ==================== 第二步：仅在 14:50 尾盘执行顺势加仓与新突破建仓 ====================
    if not is_signal_bar:
        return

    total_value = context.portfolio.total_value
    max_equity_val = total_value * g.max_total_exposure

    # 2A. 老仓顺势推仓（不受全市场过热上限限制，让已有主升浪仓位吃满利润）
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
        if current_price is None or current_price <= ind['ma60'] or current_price <= ind['ma120']:
            continue
        if sec_data.high_limit and current_price >= sec_data.high_limit * 0.999:
            continue

        next_add_price = st['last_entry_price'] + g.add_atr_mult * st['entry_atr']
        max_chase_price = st['last_entry_price'] + g.max_add_gap_atr * st['entry_atr']
        if next_add_price <= current_price <= max_chase_price:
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
                    st['breakeven_locked'] = False
                    check_and_apply_profit_lock(st, new_avg_cost, ind['atr'])

                    log.info(
                        '[加仓 %d/%d] %s(%s) | 成交价: %.4f | 均价: %.4f | 保护线: %.4f | 保本锁: %s'
                        % (
                            st['tranche_count'], g.max_tranches, g.code_to_name[code], code,
                            add_price, new_avg_cost, st['hard_stop'], str(st['breakeven_locked']),
                        )
                    )

    # 2B. 宏观宽度区间判断（分歧走强放行，冰点阴跌与一致高潮不开新首仓）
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
    if breadth_60 < g.min_breadth_60 or breadth_60 > g.max_breadth_60:
        return

    # 2C. 筛选站上半年线（MA120）且放量突破 20 日高点的行业龙头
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
        if current_price is None or current_price <= ind['high20']:
            continue
        if current_price <= ind['ma60'] or current_price <= ind['ma120']:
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
            st['first_entry_price'] = entry_price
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
    log.info('================ V4 主升浪策略 MODE=%d 归因汇总 (共 %d 笔 | 战役胜率 %.1f%%) ================' % (g.mode, n, wr))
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
