# -*- coding: utf-8 -*-
"""
A股核心宽基「第二波主升浪」趋势策略（聚宽日频版）

设计目标：
    针对 A 股“牛短熊长、熊市脉冲诱多频发”特征，主动放弃一浪鱼头与短命脉冲，
    不追逐水下首次突破，仅参与经过回踩检验的大级别第二波主升浪，并采用浮盈垫慢速推仓控制假突破回吐。

四大核心机制：
    1. 半年线牛熊分界门控（防崩盘后水下 B 浪诱多）：
       要求收盘位于 MA120 支撑带上方且 MA120 脱离瀑布式下行，杜绝股灾后超跌反弹误判为主升浪。
    2. 一浪立结构 + 周线级回踩不破 + 二波颈线突破（季线 12% 黄金起涨区）：
       一浪须有效攻克 MA60（高点超 MA60 >= 1N、距前 40 日低点涨幅 >= 2N）；
       随后经历 5~35 个交易日缩量消化（回调 >= 0.8N，守住一浪涨幅 75% 水位与 MA60 趋势带）；
       当收盘放量阳线重破一浪收盘峰值，且距 MA60 乖离 <= 12%（拒绝五浪高位接盘）时触发二波入场。
    3. 浮盈安全垫解锁慢速推仓（50% -> 100%）：
       首仓仅动用槽位目标敞口的 50% 试错，以“二浪回踩低点 - 0.3N”与“-2N”较紧者做窄止损；
       须持仓满 5 个交易日且首仓积累 >= +1.8N 浮盈垫后，方可解锁 100% 满额仓位。
    4. 同频配对单调棘轮吊灯止盈 + 暴利后高位冷却：
       按 max_t(High_t - 4.0 * ATR20_t) 棘轮护航长牛；单笔净赚 >= 20% 离场后强制冷却 15 日防双顶诱多。

模式切换（修改 MODE_ID）：
    0 = 沪深300ETF (510300) | 1 = 中证500ETF (510500) | 2 = 中证1000ETF (512100)
    3 = 创业板ETF  (159915) | 4 = 四大宽基双槽位择强组合（默认）
"""

from jqdata import *
import builtins
import datetime
import json
import numpy as np
import pandas as pd

MODE_ID = 4
ETFS = ['510300.XSHG', '510500.XSHG', '512100.XSHG', '159915.XSHE']
MAX_SLOTS = 2 if MODE_ID == 4 else 1
CASH_BUFFER_RATIO = 0.005
SUMMARY_DATE = datetime.date(2026, 11, 27)
FIELDS = ['open', 'high', 'low', 'close', 'volume']


def initialize(context):
    set_option('avoid_future_data', True)
    set_option('use_real_price', True)
    set_benchmark('000300.XSHG')
    set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=0.0002,
                            close_commission=0.0002, close_today_commission=0,
                            min_commission=5.0), type='fund')
    set_slippage(PriceRelatedSlippage(0.001), type='fund')
    log.set_level('order', 'error')
    log.set_level('system', 'error')
    g.codes = ETFS if MODE_ID == 4 else [ETFS[MODE_ID]]
    g.held = {}
    g.cooldown_left = dict.fromkeys(g.codes, 0)
    run_daily(rebalance, time='open')
    run_daily(after_close_summary, time='after_close')


def rolling(values, width, offset=0):
    result = np.full(len(values) + offset, np.nan)
    if len(values) >= width:
        result[width - 1 + offset:] = np.convolve(values, np.ones(width) / width, 'valid')
    return result


def detect_wave2(o, h, l, c, v, ma20_arr, ma60_arr, ma120_arr, atr20_arr):
    t = len(c) - 1
    m, n, h120, a = ma20_arr, ma60_arr, ma120_arr, atr20_arr
    miss = (False, None, None, None)
    if np.isfinite(h120[t]) and np.isfinite(h120[t - 5]):
        if not (c[t] >= h120[t] - 0.6 * a[t] and h120[t] - h120[t - 5] >= -0.40 * a[t]):
            return miss
    elif not n[t] >= n[t - 5]:
        return miss
    if not (c[t] > o[t] and c[t] > m[t] and c[t] > n[t]
            and c[t] <= 1.12 * n[t]
            and (n[t] >= n[t-5] or (m[t] > n[t] and m[t] > m[t-5]))
            and c[t] - m[t] <= 3.2 * a[t]):
        return miss
    peaks = []
    for p in range(builtins.max(60, t - 35), t - 4):
        if not (c[t] > c[p] > n[p] and h[p] - n[p] >= a[p]):
            continue
        base = float(np.min(l[builtins.max(0, p - 40):p + 1]))
        adv = float(h[p] - base)
        pb = slice(p + 1, t)
        low = float(np.min(l[pb]))
        if (adv >= 2 * a[p] and np.max(c[pb]) <= c[p]
                and h[p] - low >= 0.8 * a[p] and low >= base + 0.25 * adv
                and np.all(c[pb] - n[pb] >= -0.6 * a[pb])
                and np.mean(c[p:t+1] >= n[p:t+1]) >= 0.70
                and v[t] >= 0.90 * np.mean(v[pb])):
            peaks.append((c[p], p, low))
    if not peaks:
        return miss
    _, p, low = builtins.max(peaks)
    w1_strength = float((h[p] - np.min(l[builtins.max(0, p - 40):p + 1])) / a[p])
    return True, low, t - p, w1_strength


def read_bars(code, bars_held):
    data = attribute_history(code, builtins.max(160, bars_held + 45), '1d', FIELDS,
                             skip_paused=True, df=False, fq='pre')
    o, h, l, c, v = [np.asarray(data[k], dtype=float) for k in FIELDS]
    if len(c) < builtins.max(85, bars_held + 20) or not np.isfinite([o, h, l, c, v]).all():
        return None
    tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    return o, h, l, c, v, rolling(c, 20), rolling(c, 60), rolling(c, 120), rolling(tr, 20, 1)


def holding_signal(st, data):
    o, h, _, c, _, m, n, _, a = data
    costs = [float(o[-b['bars_ago']]) * b['fill_ratio'] for b in st['batches']]
    # Translate the original fill quantities into today's adjusted share units.
    weights = [b['gross'] / cost for b, cost in zip(st['batches'], costs)]
    avg = float(np.average(costs, weights=weights))
    first = costs[0]
    bars = st['bars_held']
    trail = builtins.max(float(h[i] - 4 * a[i]) for i in range(len(c) - bars, len(c)))
    structural = c[-bars-1] * st['pb_low_ratio'] - 0.3 * a[-1]
    hard = first - 2 * a[-1]
    floor = builtins.max(structural, hard)
    reason = 'PULLBACK_LOW_STOP' if structural >= hard else 'HARD_STOP_2N'
    cushion = first - 0.5 * a[-1]
    if st['stage'] >= 2 and cushion >= floor:
        floor, reason = cushion, 'STAGE2_CUSHION_STOP'
    if c[-1] <= builtins.max(floor, trail):
        return ('CHANDELIER_TRAIL' if trail >= floor else reason), False
    if trail < avg and c[-1] < n[-1] - 0.6 * a[-1]:
        return 'TREND_FAIL_MA60', False
    scale = (st['stage'] == 1 and bars >= 5 and c[-1] >= first + 1.8 * a[-1]
             and c[-1] > m[-1] and c[-1] > n[-1])
    return None, scale


def close_campaign(context, code, today, reason):
    st = g.held[code]
    st['exit_reason'] = reason
    fill = order_target(code, 0)
    if not fill or not fill.filled:
        return
    st['sell_net'] += fill.price * fill.filled - fill.commission
    if code in context.portfolio.positions and context.portfolio.positions[code].total_amount > 0:
        return
    pnl = st['sell_net'] - st['buy_cost']
    ret = 100 * pnl / st['buy_cost']
    log.info('CAMPAIGN_EXIT|mode=%d|code=%s|entry_dt=%s|exit_dt=%s|bars=%d|stage=%d|pb_bars=%d|net_ret_pct=%.4f|pnl_cny=%.2f|buy_cost=%.2f|sell_net=%.2f|reason=%s'
             % (MODE_ID, code, st['entry_dt'], today, st['bars_held'], st['stage'],
                st['pb_bars'], ret, pnl, st['buy_cost'], st['sell_net'], reason))
    del g.held[code]
    if ret >= 20.0:
        g.cooldown_left[code] = 15


def buy(context, code, price, target, st):
    current = context.portfolio.positions[code].total_amount if code in g.held else 0
    if target - current * price < 100 * price:
        return
    fill = order_target_value(code, target)
    if fill and fill.is_buy and fill.filled > 0:
        gross = float(fill.filled * fill.price)
        st['batches'].append(dict(fill_ratio=float(fill.price / price), bars_ago=0, gross=gross))
        st['buy_cost'] += gross + fill.commission
        st['stage'] = len(st['batches'])
        g.held[code] = st


def rebalance(context):
    today = context.current_dt.date()
    quotes = get_current_data()
    scales, entries = [], []
    for code in g.codes:
        st = g.held.get(code)
        if not st and g.cooldown_left[code] > 0:
            g.cooldown_left[code] -= 1
            continue
        info = get_security_info(code)
        if info is None or not info.start_date <= today <= info.end_date:
            continue
        q = quotes[code]
        if q.paused:
            continue
        if st:
            st['bars_held'] += 1
            for b in st['batches']:
                b['bars_ago'] += 1
        price = q.day_open
        if not np.isfinite(price) or price <= 0 or price >= q.high_limit or price <= q.low_limit:
            continue
        data = read_bars(code, st['bars_held'] if st else 0)
        if data is None:
            continue
        c, a = data[3][-1], data[-1][-1]
        vol = builtins.min(1.0, 0.035 / (2 * a / c)) if a > 0 else 1.0
        fraction = (1 - CASH_BUFFER_RATIO) * vol / MAX_SLOTS
        if st:
            reason, scale = holding_signal(st, data)
            reason = st.get('exit_reason') or reason
            if reason:
                close_campaign(context, code, today, reason)
            elif scale:
                scales.append((code, price, fraction, st))
        else:
            ok, low, bars, score = detect_wave2(*data)
            if ok:
                entries.append((score, code, price, fraction, dict(
                    entry_dt=str(today), bars_held=0, stage=0, batches=[], buy_cost=0.,
                    sell_net=0., pb_low_ratio=float(low / c), pb_bars=bars, w1_peak_bars_ago=bars)))
    for code, price, fraction, st in scales:
        buy(context, code, price, fraction * context.portfolio.total_value, st)
    for _, code, price, fraction, st in sorted(entries, key=lambda e: -e[0]):
        if len(g.held) >= MAX_SLOTS:
            break
        buy(context, code, price, 0.5 * fraction * context.portfolio.total_value, st)


def after_close_summary(context):
    if context.current_dt.date() != SUMMARY_DATE:
        return
    for code, st in g.held.items():
        value = float(context.portfolio.positions[code].value)
        log.info('CAMPAIGN_OPEN_END|' + json.dumps(dict(st, code=code, mode=MODE_ID,
                 market_value=value, pnl_cny=value + st['sell_net'] - st['buy_cost'])))
    for code in g.codes:
        start = builtins.max(context.run_params.start_date, get_security_info(code).start_date)
        frame = get_price(code, start_date=start, end_date=SUMMARY_DATE, frequency='daily',
                          fields=['open', 'close', 'volume'], skip_paused=True, fq='pre')
        frame = frame.loc[frame.volume > 0].dropna()
        nav = frame.close / float(frame.open.iloc[0])
        log.info('ETF_BH_SUMMARY|' + json.dumps(dict(code=code, first=str(nav.index[0].date()),
                 last=str(nav.index[-1].date()), cum_ret=float(nav.iloc[-1] - 1),
                 max_dd=float((nav / np.maximum(nav.cummax(), 1.) - 1).min()))))
        # Export dated adjusted NAV for exact subwindow and yearly comparisons.
        for i in range(0, len(nav), 40):
            block = nav.iloc[i:i+40]
            log.info('ETF_BH_NAV|' + code + '|' + ','.join(
                '%s=%.10f' % (day.strftime('%Y%m%d'), val) for day, val in block.items()))
