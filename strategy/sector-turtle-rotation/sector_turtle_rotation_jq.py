# -*- coding: utf-8 -*-
"""
纯 A 股多行业 ETF 海龟趋势轮动策略（聚宽分钟级回测）

实验版本开关（控制变量对比）：
- VERSION = 1（V1 纯扩容基线）：
    保留原单标的策略核心规则（20日高点入场 + 0.5N×4批等权建仓 + +2N保本锁 + 20日低点止盈），
    扩展至五大阵营 17 只纯 A 股高流动性行业 ETF，采用「4槽位 + 同簇互斥 + 波动率归一化动量优选」。
- VERSION = 2（V2 适配行业脉冲节奏）：
    在 V1 完全相同的标的池、槽位与 +2N 保本锁基础上，针对 A 股行业轮动脉冲特征做两项调整：
    1) 建仓前置为 2 批（[0.50, 0.50]，+0.5N 加满单槽位），减少连续跳空追高对持仓均价的抬升；
    2) 离场提速为经典海龟非对称通道「20日高点入 / 10日低点出」，锁住行业轮动主升浪浮盈并加速槽位流转。
"""

from jqdata import *
import numpy as np


# ==================== 顶层实验开关（供参数扫描自动替换） ====================
VERSION = 1  # 1 = V1(4批建仓 + 20日低点止盈), 2 = V2(2批建仓 + 10日低点止盈)


# ==================== 纯 A 股五大行业簇标的池 ====================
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
MAX_SLOTS = 4                   # 最多同时持有 4 个不同行业簇（每槽位上限 25% 总资产）
MIN_AVG_MONEY_20D = 15000000.0  # 候选入场要求近 20 日均成交额 >= 1500 万元
MIN_ORDER_CASH = 1500.0         # 最小下单金额保护
CHECK_MINUTE_STEP = 5           # 每 5 分钟检查一次盘中信号（09:30, 09:35, ..., 14:55）


def make_empty_state():
    return {
        'hard_stop': None,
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

    # 与原单标的回测完全一致的 ETF 交易成本（免印花税，佣金万三，最低 5 元）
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

    # 版本差异化参数（严格控制变量）
    g.version = int(VERSION)
    g.entry_window = 20
    g.atr_window = 20
    g.atr_mult = 2.0
    g.breakeven_atr_mult = 2.0
    g.add_atr_mult = 0.5

    if g.version == 1:
        g.exit_window = 20
        g.tranche_weights = [0.25, 0.25, 0.25, 0.25]
    else:
        g.exit_window = 10
        g.tranche_weights = [0.50, 0.50]

    # 构建标的映射表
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
        '=== 初始化多行业海龟轮动策略 VERSION=V%d | 入场=%dd | 止盈=%dd | 批次=%s | 槽位=%d ==='
        % (g.version, g.entry_window, g.exit_window, str(g.tranche_weights), MAX_SLOTS)
    )


def record_closed_campaign(code, exit_date, reason):
    st = g.pos_state[code]
    cost = st['cost_sum']
    proceeds = st['proceeds_sum']
    pnl = proceeds - cost
    ret_pct = (proceeds / cost - 1.0) * 100.0 if cost > 0 else 0.0
    rec = {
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
    }
    g.campaigns.append(rec)


def before_trading_start(context):
    """每日 09:00 盘前批量计算各行业 ETF 的高低点通道、ATR(20)、均线动量及除权除息校准"""
    today = context.current_dt.date()
    need_days = max(g.entry_window, g.exit_window, g.atr_window + 1)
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

        # 仅对当前持仓标的检测除权除息/份额拆分并同步校准止损与加仓基准
        if held_amt > 0 and st['hard_stop'] is not None:
            raw_df = attribute_history(
                code,
                1,
                unit='1d',
                fields=['close'],
                skip_paused=True,
                df=True,
                fq=None,
            )
            if raw_df is not None and len(raw_df) == 1:
                yest_pre_close = float(df['close'].iloc[-1])
                yest_raw_close = float(raw_df['close'].iloc[-1])
                if yest_raw_close > 0:
                    adj_ratio = yest_pre_close / yest_raw_close
                    if abs(adj_ratio - 1.0) > 1e-6:
                        if st['breakeven_locked']:
                            st['hard_stop'] = pos.avg_cost
                        else:
                            st['hard_stop'] *= adj_ratio
                            st['hard_stop'] = min(st['hard_stop'], pos.avg_cost)
                        if st['last_entry_price'] is not None:
                            st['last_entry_price'] *= adj_ratio
                        if st['entry_atr'] is not None:
                            st['entry_atr'] *= adj_ratio
                        log.info(
                            '[除权除息校准] %s(%s) 系数: %.6f | 保护线: %.4f'
                            % (g.code_to_name[code], code, adj_ratio, st['hard_stop'])
                        )

        entry_high = float(df['high'].iloc[-g.entry_window:].max())
        exit_low = float(df['low'].iloc[-g.exit_window:].min())
        ma20 = float(df['close'].iloc[-20:].mean())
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
            'entry_high': entry_high,
            'exit_low': exit_low,
            'ma20': ma20,
            'atr': atr,
            'liquid': avg_money_20 >= MIN_AVG_MONEY_20D,
        }


def handle_data(context, data):
    """盘中每 5 分钟执行一次持仓风控/推仓与跨行业突破选强"""
    if context.current_dt.minute % CHECK_MINUTE_STEP != 0:
        return
    if not g.daily_ind:
        return

    current_data = get_current_data()
    today = context.current_dt.date()
    max_tranches = len(g.tranche_weights)
    slot_budget = context.portfolio.total_value / float(MAX_SLOTS)

    # ==================== 第一步：优先处理已持仓标的（离场 / 保本锁 / 顺势加仓） ====================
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
        total_amount = pos.total_amount
        closeable_amount = pos.closeable_amount
        avg_cost = pos.avg_cost
        st = g.pos_state[code]

        # 0. 处理 T+1 跨日待清空尾仓
        if st['pending_clear']:
            if closeable_amount > 0:
                order_obj = order(code, -closeable_amount)
                if order_obj is not None and order_obj.filled != 0:
                    filled = abs(order_obj.filled)
                    st['proceeds_sum'] += filled * order_obj.price - estimate_comm(order_obj)
                    st['last_sell_date'] = today
                    rem = context.portfolio.positions[code].total_amount if code in context.portfolio.positions else 0
                    log.info(
                        '[清仓-T+1尾仓] %s(%s) | 成交价: %.4f | 数量: %d'
                        % (g.code_to_name[code], code, order_obj.price, filled)
                    )
                    if rem <= 0:
                        record_closed_campaign(code, today, st['exit_reason_pending'] or '止损/止盈')
                        reset_code_state(code)
            continue

        if st['entry_atr'] is None:
            st['entry_atr'] = ind['atr']
        if st['hard_stop'] is None:
            st['hard_stop'] = avg_cost - g.atr_mult * ind['atr']
        if st['last_entry_price'] is None:
            st['last_entry_price'] = avg_cost
        if st['tranche_count'] == 0:
            st['tranche_count'] = 1

        # 1. 离场防线检查：StopPrice = max(HardStop, ExitLow)
        stop_price = max(st['hard_stop'], ind['exit_low'])
        if current_price <= stop_price:
            if ind['exit_low'] >= st['hard_stop']:
                reason = '%d日低点止盈' % g.exit_window
            elif st['breakeven_locked']:
                reason = '保本线离场'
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
                        '[清仓-%s] %s(%s) | 现价: %.4f | 触发线: %.4f (保护线: %.4f, %d日低: %.4f, 均价: %.4f) | 批数: %d/%d'
                        % (
                            reason, g.code_to_name[code], code, current_price, stop_price,
                            st['hard_stop'], g.exit_window, ind['exit_low'], avg_cost,
                            st['tranche_count'], max_tranches,
                        )
                    )
                    if rem <= 0:
                        record_closed_campaign(code, today, reason)
                        reset_code_state(code)
                    else:
                        st['pending_clear'] = True
                        st['exit_reason_pending'] = reason
            else:
                # 当日刚开首仓即触发止损，受 T+1 限制标记次日开盘清空
                st['pending_clear'] = True
                st['exit_reason_pending'] = reason
            continue

        # 2. 脱离成本区（现价 >= 均价 + 2N）：锁定保本均价
        if (not st['breakeven_locked']) and current_price >= avg_cost + g.breakeven_atr_mult * ind['atr']:
            st['hard_stop'] = avg_cost
            st['breakeven_locked'] = True
            log.info(
                '[锁定保本] %s(%s) 现价: %.4f >= 均价+2N | 保护线锁于均价: %.4f (%d日低: %.4f)'
                % (g.code_to_name[code], code, current_price, st['hard_stop'], g.exit_window, ind['exit_low'])
            )

        # 3. 顺势金字塔加仓（每涨 +0.5N 加 1 批，单日最多买 1 次）
        if st['tranche_count'] < max_tranches and st['last_buy_date'] != today:
            next_add_price = st['last_entry_price'] + g.add_atr_mult * st['entry_atr']
            if current_price >= next_add_price:
                target_cash = slot_budget * g.tranche_weights[st['tranche_count']]
                buy_cash = min(target_cash, context.portfolio.available_cash * 0.995)
                if buy_cash >= MIN_ORDER_CASH:
                    order_obj = order_value(code, buy_cash)
                    if order_obj is not None and order_obj.filled > 0:
                        add_price = order_obj.price
                        st['tranche_count'] += 1
                        st['max_tranche_reached'] = max(st['max_tranche_reached'], st['tranche_count'])
                        st['last_entry_price'] = add_price
                        st['last_buy_date'] = today
                        st['cost_sum'] += order_obj.filled * add_price + estimate_comm(order_obj)

                        new_avg_cost = context.portfolio.positions[code].avg_cost
                        raw_stop = add_price - g.atr_mult * ind['atr']
                        capped_stop = min(raw_stop, new_avg_cost)
                        st['hard_stop'] = min(max(st['hard_stop'], capped_stop), new_avg_cost)

                        if current_price >= new_avg_cost + g.breakeven_atr_mult * ind['atr']:
                            st['hard_stop'] = new_avg_cost
                            st['breakeven_locked'] = True
                        else:
                            st['breakeven_locked'] = abs(st['hard_stop'] - new_avg_cost) <= 1e-5

                        log.info(
                            '[加仓 %d/%d] %s(%s) | 成交价: %.4f | 均价: %.4f | 保护线: %.4f'
                            % (st['tranche_count'], max_tranches, g.code_to_name[code], code, add_price, new_avg_cost, st['hard_stop'])
                        )

    # ==================== 第二步：统计剩余可用槽位与已占用行业簇，截面优选突破龙头 ====================
    active_codes = [
        c for c in g.all_codes
        if c in context.portfolio.positions and context.portfolio.positions[c].total_amount > 0
    ]
    free_slots = MAX_SLOTS - len(active_codes)
    if free_slots <= 0:
        return

    occupied_clusters = set(g.code_to_cluster[c] for c in active_codes)

    # 每个未占用行业簇内，挑出已突破 20 日高点且动量最强的一只代表 ETF
    best_per_cluster = {}
    for code, ind in g.daily_ind.items():
        cluster = g.code_to_cluster[code]
        if cluster in occupied_clusters:
            continue
        if not ind['liquid']:
            continue
        st = g.pos_state[code]
        if st['last_sell_date'] == today:
            continue

        sec_data = current_data[code]
        if sec_data.paused:
            continue
        current_price = sec_data.last_price
        if current_price is None or current_price <= ind['entry_high']:
            continue
        # 涨停封死无法买入则跳过
        if sec_data.high_limit and current_price >= sec_data.high_limit * 0.999:
            continue

        # 波动率归一化动量得分：(现价 - MA20) / ATR20
        rs_score = (current_price - ind['ma20']) / ind['atr']
        prev_best = best_per_cluster.get(cluster)
        if prev_best is None or rs_score > prev_best[0]:
            best_per_cluster[cluster] = (rs_score, code, current_price, ind)

    if not best_per_cluster:
        return

    # 跨行业簇按动量得分从高到低排序，依次填入空余槽位
    ranked_candidates = sorted(best_per_cluster.values(), key=lambda x: x[0], reverse=True)
    for rs_score, code, current_price, ind in ranked_candidates[:free_slots]:
        target_cash = slot_budget * g.tranche_weights[0]
        buy_cash = min(target_cash, context.portfolio.available_cash * 0.995)
        if buy_cash < MIN_ORDER_CASH:
            break

        order_obj = order_value(code, buy_cash)
        if order_obj is not None and order_obj.filled > 0:
            entry_price = order_obj.price
            st = g.pos_state[code]
            st['entry_atr'] = ind['atr']
            st['last_entry_price'] = entry_price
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
                '[建仓 1/%d] %s(%s/%s) | 成交价: %.4f | 20日高: %.4f | RS: %.2f | 初始2N止损: %.4f'
                % (
                    max_tranches, g.code_to_name[code], code, g.code_to_cluster[code],
                    entry_price, ind['entry_high'], rs_score, st['hard_stop'],
                )
            )


def on_strategy_end(context):
    """回测结束输出分原因、分行业簇、分 ETF 的完整归因统计"""
    n = len(g.campaigns)
    log.info('================ 多行业海龟轮动 V%d 战役归因汇总 (共 %d 笔已平仓战役) ================' % (g.version, n))
    if n == 0:
        return

    by_reason = {}
    by_cluster = {}
    by_etf = {}
    for c in g.campaigns:
        by_reason.setdefault(c['reason'], []).append(c)
        by_cluster.setdefault(c['cluster'], []).append(c)
        by_etf.setdefault((c['code'], c['name']), []).append(c)

    log.info('--- [1] 按离场原因拆解 ---')
    for r, items in sorted(by_reason.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        wins = sum([1 for i in items if i['pnl'] > 0])
        tot_pnl = sum([i['pnl'] for i in items])
        avg_ret = float(np.mean([i['ret_pct'] for i in items]))
        log.info('  %-12s | 笔数: %3d | 胜率: %5.1f%% | 笔均涨跌: %+6.2f%% | 净盈亏: %+10.1f 元'
                 % (r, len(items), 100.0 * wins / len(items), avg_ret, tot_pnl))

    log.info('--- [2] 按五大行业簇拆解 ---')
    for cl, items in sorted(by_cluster.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        wins = sum([1 for i in items if i['pnl'] > 0])
        tot_pnl = sum([i['pnl'] for i in items])
        log.info('  %-10s | 笔数: %3d | 胜率: %5.1f%% | 净盈亏: %+10.1f 元'
                 % (cl, len(items), 100.0 * wins / len(items), tot_pnl))

    log.info('--- [3] 按具体行业 ETF 拆解 ---')
    for (code, name), items in sorted(by_etf.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        wins = sum([1 for i in items if i['pnl'] > 0])
        tot_pnl = sum([i['pnl'] for i in items])
        max_ret = max([i['ret_pct'] for i in items])
        log.info('  %s(%s) | 笔数: %2d | 胜: %2d | 最大单笔标的收益: %+6.2f%% | 净盈亏: %+9.1f 元'
                 % (name, code, len(items), wins, max_ret, tot_pnl))
