# -*- coding: utf-8 -*-
"""
纯 A 股多行业 ETF 稳态主升浪轮动策略（日频定型版：对数斜率×R² + 共振冲量点火 + 牛熊共振目标波动率控仓）

==================== 四大核心交易直觉与经济学原理 ====================
1. 选马（双态主升浪捕获，五大宏观行业簇同簇最多持 1 只，聚焦最强 Top 2 主线）：
   - 稳态机构主升浪：基于 T-1 日 20 日前复权收盘价计算平滑趋势得分 Score = expm1(250 × slope) × R² >= 0.20，
     要求个券三线顺上（Close > MA10, MA20, MA60 且 MA20 > MA60）且乖离率 <= 2.8 ATR，拒绝一日游脉冲噪音与高位接飞刀；
   - 全市场共振冲量点火（is_thrust）：当全池季线宽度 10 日跃升 >= 25%，或短期宽度（站上 MA20 占比）>= 70% 且季线宽度 >= 35% 回升时，
     豁免周频等待与均线滞后，放行放量（量比 >= 1.25）突破 20 日高点的领涨先锋，第一时间捕获每轮牛市/结构牛起爆点。

2. 择时（宏观行业宽度钟摆）：
   - 冰点休息：季线宽度 Breadth_60 < 35% 或月线宽度 Breadth_20 < 30% 时停止新开仓，空仓防守；
   - 退潮不接：Breadth_60 < 55% 且较 10 日前水平回落时不逆势买末端补涨；
   - 久盘钝化不追高：Breadth_60 > 82% 且 10 日前已 >= 75%（高位亢奋超两周）时暂停新开首仓。

3. 定仓（目标波动率头寸 + 牛熊共振油门）：
   - 波动率反比基础仓位：w_base = min(w_max, σ_slot / σ_20)，稳态趋势给足重仓，疯牛高波自动降权；
   - 牛熊共振分层：当沪深 300 站在 120 日半年线上方且行业宽度 >= 50%（全面牛市共振）或触发共振冲量时 100% 释放仓位；
     其余存量结构博弈期按 0.50 倍审慎参与结构牛，兼顾牛市弹性与熊市抗回撤。

4. 护盘（日线收盘确认破位，次日开盘执行 —— 免疫盘中洗盘下影线）：
   - 初始保护止损 max(均价 - 2.0 × ATR20, 均价 × 94.5%)；收盘脱离均价 +2.0 × ATR20 后上锁保本垫（均价 + 0.25 × ATR20）；
   - 常态以 15 日通道低点与 Highest_Close - 3.2 × ATR20 吊灯跟踪长牛，单笔峰值浮盈达 +30% 后吊灯自动收紧至 2.2 × ATR20 锁住脉冲大顶。

==================== 同一套无过拟合规则下的三档风险敞口旋钮 ====================
- RISK_LEVEL = 1 [严控<10%回撤档] 单槽上限 25% (σ_slot=5.1%) — 适配严格 <10% 独立账户回撤约束（回测 e2ab0187：+76.64%，最大回撤 9.60%，胜率 37.68%，盈亏比 2.777）
- RISK_LEVEL = 2 [均衡标准档]     单槽上限 34% (σ_slot=6.8%) — 适配 ~12.5% 回撤约束（回测 4e2f9ec4：+115.48%，年化 10.54%，胜率 39.71%，盈亏比 2.833）
- RISK_LEVEL = 3 [满额高弹旗舰档] 单槽上限 42% (σ_slot=8.5%) — 适配 Portable Alpha 独立进攻子账户（默认推荐，回测 a638dcc7：+169.06%，年化 13.79%，夏普 0.82）
"""

from jqdata import *
import numpy as np


RISK_LEVEL = 3  # 1 = 严控<10%回撤档, 2 = 均衡标准档, 3 = 满额高弹旗舰档(默认推荐)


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


def calc_slope_r2(closes):
    n = len(closes)
    if n < 10:
        return -1.0, 0.0
    y = np.log(np.maximum(closes, 1e-8))
    x = np.arange(n, dtype=float)
    xm = x - np.mean(x)
    ym = y - np.mean(y)
    denom = float(np.dot(xm, xm))
    if denom <= 0:
        return -1.0, 0.0
    slope = float(np.dot(xm, ym)) / denom
    ss_tot = float(np.dot(ym, ym))
    if ss_tot <= 1e-12:
        return 0.0, 0.0
    resid = ym - slope * xm
    r2 = max(0.0, 1.0 - float(np.dot(resid, resid)) / ss_tot)
    ann_ret = float(np.expm1(np.clip(slope * 250.0, -2.0, 5.0)))
    return ann_ret * r2, r2


def make_empty_state():
    return {
        'entry_price': None,
        'highest_close': None,
        'hard_stop': None,
        'be_locked': False,
        'active': False,
        'cooldown_until': 0,
        'entry_date': None,
        'cost_sum': 0.0,
        'proceeds_sum': 0.0,
    }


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

    g.risk_level = int(RISK_LEVEL)
    g.day_idx = 0
    g.lookback = 20
    g.min_score = 0.20
    g.max_slots = 2
    g.max_total_exp = 0.92
    g.low_chan_win = 15
    g.max_loss_pct = 0.055
    g.min_b60 = 0.35
    g.struct_scale = 0.50
    g.trail_atr = 3.2
    g.parabolic_gain = 0.30
    g.tight_trail_atr = 2.2

    if g.risk_level == 1:
        g.w_max = 0.25
        g.vol_tgt = 0.051
    elif g.risk_level == 2:
        g.w_max = 0.34
        g.vol_tgt = 0.068
    else:
        g.w_max = 0.42
        g.vol_tgt = 0.085

    g.code_to_cluster = {}
    g.code_to_name = {}
    g.all_codes = []
    for cl, items in SECTOR_CLUSTERS.items():
        for code, name in items:
            g.code_to_cluster[code] = cl
            g.code_to_name[code] = name
            g.all_codes.append(code)

    g.pos_state = {c: make_empty_state() for c in g.all_codes}
    g.campaigns = []

    run_daily(on_open, time='open')


def close_campaign(code, today, reason):
    st = g.pos_state[code]
    cd = g.day_idx + 4
    if st['cost_sum'] > 0:
        pnl = st['proceeds_sum'] - st['cost_sum']
        ret = (st['proceeds_sum'] / st['cost_sum'] - 1.0) * 100.0
        g.campaigns.append({
            'code': code,
            'name': g.code_to_name[code],
            'cluster': g.code_to_cluster[code],
            'entry': str(st['entry_date']),
            'exit': str(today),
            'pnl': pnl,
            'ret': ret,
            'reason': reason,
        })
    nxt = make_empty_state()
    nxt['cooldown_until'] = cd
    g.pos_state[code] = nxt


def compute_ind(context):
    today = context.current_dt.date()
    ind_map = {}
    v60, a60, a20, lag_v, lag_a = 0, 0, 0, 0, 0

    bm_df = attribute_history(BENCHMARK_CODE, 120, unit='1d', fields=['close'], skip_paused=True, df=True, fq='pre')
    bench_bull = False
    if bm_df is not None and len(bm_df) >= 120:
        bench_bull = float(bm_df['close'].iloc[-1]) > float(bm_df['close'].mean())

    for code in g.all_codes:
        try:
            info = get_security_info(code)
        except Exception:
            info = None
        if info is None or info.start_date > today:
            continue

        df = attribute_history(
            code,
            75,
            unit='1d',
            fields=['high', 'low', 'close', 'money'],
            skip_paused=True,
            df=True,
            fq='pre',
        )
        if df is None or len(df) < 60:
            continue

        st = g.pos_state[code]
        pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
        if pos is not None and pos.total_amount > 0 and st['hard_stop'] is not None:
            raw_df = attribute_history(code, 1, unit='1d', fields=['close'], skip_paused=True, df=True, fq=None)
            if raw_df is not None and len(raw_df) == 1 and float(raw_df['close'].iloc[-1]) > 0:
                adj = float(df['close'].iloc[-1]) / float(raw_df['close'].iloc[-1])
                if abs(adj - 1.0) > 1e-6:
                    st['hard_stop'] *= adj
                    if st['highest_close'] is not None:
                        st['highest_close'] *= adj
                    if st['entry_price'] is not None:
                        st['entry_price'] *= adj

        closes = df['close'].values
        highs = df['high'].values
        lows = df['low'].values
        c = float(closes[-1])
        ma10 = float(np.mean(closes[-10:]))
        ma20 = float(np.mean(closes[-20:]))
        ma60 = float(np.mean(closes[-60:]))
        avg_m20 = float(np.mean(df['money'].values[-20:]))
        m_last = float(df['money'].values[-1])

        v60 += 1
        if c > ma60:
            a60 += 1
        if c > ma20:
            a20 += 1
        if len(closes) >= 70:
            lag_v += 1
            if float(closes[-11]) > float(np.mean(closes[-70:-10])):
                lag_a += 1

        hi = highs[-20:]
        lo = lows[-20:]
        pc = closes[-21:-1]
        tr = np.maximum(hi - lo, np.maximum(np.abs(hi - pc), np.abs(lo - pc)))
        atr = float(np.mean(tr))
        if atr <= 0 or np.isnan(atr):
            continue

        rets = np.diff(closes[-21:]) / np.maximum(closes[-21:-1], 1e-8)
        ann_vol = max(0.10, float(np.std(rets, ddof=1) * np.sqrt(250.0)))
        sc, r2 = calc_slope_r2(closes[-g.lookback:])

        ind_map[code] = {
            'close': c,
            'ma10': ma10,
            'ma20': ma20,
            'ma60': ma60,
            'high20_prev': float(np.max(highs[-21:-1])),
            'low_chan': float(np.min(lows[-g.low_chan_win:])),
            'atr': atr,
            'ann_vol': ann_vol,
            'score': sc,
            'r2': r2,
            'ext_atr': (c - ma20) / atr,
            'vr': m_last / avg_m20 if avg_m20 > 0 else 0.0,
            'liquid': avg_m20 >= MIN_AVG_MONEY_20D,
        }

    b60 = float(a60) / float(v60) if v60 > 0 else 0.0
    b20 = float(a20) / float(v60) if v60 > 0 else 0.0
    b60_lag = float(lag_a) / float(lag_v) if lag_v > 0 else 0.0
    return ind_map, b60, b20, b60_lag, bench_bull


def calc_slot_weight(ann_vol, b60, bench_bull, is_thrust):
    base_w = min(g.w_max, g.vol_tgt / max(ann_vol, 0.10))
    if (bench_bull and b60 >= 0.50) or is_thrust:
        return base_w
    return base_w * g.struct_scale


def on_open(context):
    g.day_idx += 1
    today = context.current_dt.date()
    current_data = get_current_data()
    ind_map, b60, b20, b60_lag, bench_bull = compute_ind(context)
    if not ind_map:
        return

    # 1. 每日收盘确认保护线检查
    for code in g.all_codes:
        pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
        st = g.pos_state[code]
        if pos is None or pos.total_amount <= 0:
            if st['active']:
                cd = st['cooldown_until']
                nxt = make_empty_state()
                nxt['cooldown_until'] = cd
                g.pos_state[code] = nxt
            continue

        ind = ind_map.get(code)
        if ind is None or current_data[code].paused:
            continue

        c = ind['close']
        avg_cost = pos.avg_cost
        if st['entry_price'] is None:
            st['entry_price'] = avg_cost
        if st['highest_close'] is None or c > st['highest_close']:
            st['highest_close'] = c
        if st['hard_stop'] is None:
            st['hard_stop'] = max(avg_cost - 2.0 * ind['atr'], avg_cost * (1.0 - g.max_loss_pct))

        if (not st['be_locked']) and c >= avg_cost + 2.0 * ind['atr']:
            st['hard_stop'] = max(st['hard_stop'], avg_cost + 0.25 * ind['atr'])
            st['be_locked'] = True

        peak_gain = (st['highest_close'] / avg_cost - 1.0) if avg_cost > 0 else 0.0
        eff_trail = g.tight_trail_atr if peak_gain >= g.parabolic_gain else g.trail_atr
        chandelier = st['highest_close'] - eff_trail * ind['atr']
        stop_line = max(st['hard_stop'], chandelier, ind['low_chan'])

        if c < stop_line and pos.closeable_amount > 0:
            if c > avg_cost:
                reason = '高浮盈紧吊灯止盈' if peak_gain >= g.parabolic_gain else '吊灯/通道止盈'
            elif st['be_locked']:
                reason = '保本微利锁离场'
            else:
                reason = '初始保护止损'
            order_obj = order(code, -pos.closeable_amount)
            if order_obj is not None and order_obj.filled != 0:
                st['proceeds_sum'] += abs(order_obj.filled) * order_obj.price - estimate_comm(order_obj)
                rem = context.portfolio.positions[code].total_amount if code in context.portfolio.positions else 0
                if rem <= 0:
                    close_campaign(code, today, reason)

    is_thrust = (b60 - b60_lag >= 0.25) or (b20 >= 0.70 and b60 >= g.min_b60 and b60 > b60_lag)
    if ((g.day_idx - 1) % 5 != 0) and (not is_thrust):
        return

    stale_climax = (b60 > 0.82 and b60_lag >= 0.75)
    macro_ok = (not stale_climax) and (
        (b60 >= 0.55 and b20 >= 0.35)
        or (b60 >= g.min_b60 and b20 >= 0.30 and b60 >= b60_lag - 1e-6)
    )
    if not macro_ok:
        return

    total_val = context.portfolio.total_value
    max_eq = total_val * g.max_total_exp

    if bench_bull and b60 >= 0.55:
        for code in g.all_codes:
            pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
            st = g.pos_state[code]
            ind = ind_map.get(code)
            if pos is None or pos.total_amount <= 0 or ind is None:
                continue
            sec = current_data[code]
            if sec.paused or (sec.high_limit and sec.last_price >= sec.high_limit * 0.999):
                continue
            if ind['close'] > pos.avg_cost * 1.02 and ind['close'] > ind['ma10'] and ind['ext_atr'] <= 2.5:
                full_val = total_val * calc_slot_weight(ind['ann_vol'], b60, bench_bull, False)
                if full_val - pos.value >= total_val * 0.08:
                    cur_eq = sum([context.portfolio.positions[c].value for c in context.portfolio.positions])
                    add_cash = min(full_val - pos.value, max(0.0, max_eq - cur_eq), context.portfolio.available_cash * 0.995)
                    if add_cash >= MIN_ORDER_CASH:
                        order_obj = order_value(code, add_cash)
                        if order_obj is not None and order_obj.filled > 0:
                            st['cost_sum'] += order_obj.filled * order_obj.price + estimate_comm(order_obj)
                            new_avg = context.portfolio.positions[code].avg_cost
                            st['hard_stop'] = max(st['hard_stop'], new_avg - 1.5 * ind['atr'])

    held_codes = [
        c for c in g.all_codes
        if c in context.portfolio.positions and context.portfolio.positions[c].total_amount > 0
    ]
    free_slots = g.max_slots - len(held_codes)
    if free_slots <= 0:
        return

    occ_cl = set([g.code_to_cluster[c] for c in held_codes])
    best_per_cl = {}

    for code, ind in ind_map.items():
        cl = g.code_to_cluster[code]
        if cl in occ_cl or (not ind['liquid']) or g.pos_state[code]['cooldown_until'] > g.day_idx:
            continue
        sec = current_data[code]
        if sec.paused or (sec.high_limit and sec.last_price >= sec.high_limit * 0.999):
            continue

        c = ind['close']
        if c <= ind['ma10'] or c <= ind['ma20'] or c <= ind['ma60']:
            continue

        ok_smooth = (
            ind['ma20'] > ind['ma60']
            and ind['score'] >= g.min_score
            and ind['ext_atr'] <= 2.8
        )
        ok_thrust = (
            is_thrust
            and c > ind['high20_prev']
            and ind['vr'] >= 1.25
            and ind['ext_atr'] <= 3.8
        )
        if not (ok_smooth or ok_thrust):
            continue

        rk = ind['score'] if ind['score'] > 0 else (0.20 + 0.08 * ind['ext_atr'])
        prev = best_per_cl.get(cl)
        if prev is None or rk > prev[0]:
            best_per_cl[cl] = (rk, code, ind)

    if not best_per_cl:
        return

    for rk, code, ind in sorted(best_per_cl.values(), key=lambda x: x[0], reverse=True)[:free_slots]:
        w = calc_slot_weight(ind['ann_vol'], b60, bench_bull, is_thrust)
        cur_eq = sum([context.portfolio.positions[c].value for c in context.portfolio.positions])
        buy_cash = min(total_val * w, max(0.0, max_eq - cur_eq), context.portfolio.available_cash * 0.995)
        if buy_cash < MIN_ORDER_CASH:
            break

        order_obj = order_value(code, buy_cash)
        if order_obj is not None and order_obj.filled > 0:
            ep = order_obj.price
            st = g.pos_state[code]
            st['entry_price'] = ep
            st['highest_close'] = max(ep, ind['close'])
            st['hard_stop'] = max(ep - 2.0 * ind['atr'], ep * (1.0 - g.max_loss_pct))
            st['be_locked'] = False
            st['active'] = True
            st['entry_date'] = today
            st['cost_sum'] = order_obj.filled * ep + estimate_comm(order_obj)
            st['proceeds_sum'] = 0.0


def on_strategy_end(context):
    n = len(g.campaigns)
    wins = sum([1 for c in g.campaigns if c['pnl'] > 0])
    wr = 100.0 * wins / n if n > 0 else 0.0
    log.info('=== 主升浪定型版 RISK_LEVEL=%d 汇总: 共 %d 笔 | 战役胜率 %.1f%% ===' % (g.risk_level, n, wr))
    by_reason = {}
    by_cl = {}
    for c in g.campaigns:
        by_reason.setdefault(c['reason'], []).append(c)
        by_cl.setdefault(c['cluster'], []).append(c)
    for r, items in sorted(by_reason.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        w = sum([1 for i in items if i['pnl'] > 0])
        log.info('  %-14s | 笔数:%3d | 胜率:%5.1f%% | 净利:%+9.1f'
                 % (r, len(items), 100.0 * w / len(items), sum([i['pnl'] for i in items])))
    for cl, items in sorted(by_cl.items(), key=lambda x: -sum([i['pnl'] for i in x[1]])):
        w = sum([1 for i in items if i['pnl'] > 0])
        log.info('  %-10s | 笔数:%3d | 胜率:%5.1f%% | 净利:%+9.1f'
                 % (cl, len(items), 100.0 * w / len(items), sum([i['pnl'] for i in items])))
