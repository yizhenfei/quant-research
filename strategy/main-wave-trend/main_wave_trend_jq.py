# -*- coding: utf-8 -*-
"""
单标的主升浪趋势跟踪策略（聚宽日频定型版）

核心机制（仅 5 个经典参数，跨标的零调参通用）：
1. 双态主升启动识别：收盘突破前 20 日最高价且站上 60 日均线，同时满足
   「60 日均线走平上行（右侧顺势）」或「单日量比 >= 1.50（底部放量冲量点火）」。
2. 非对称两段试错与顺势推仓：首仓仅介入目标敞口的 50% 轻仓试错；收盘较首仓成本
   顺势推进 +0.8 * ATR20 后加满至 100%，并由 3.5% 单笔波动风险预算自动约束极端高波期敞口。
3. 逐K线同频棘轮吊灯止盈：按 max_{t}(High_t - 4.0 * ATR20_t) 单调上移止盈线，
   消除传统吊灯在牛市横盘缩量期因当期 ATR 萎缩导致的被动洗盘，真正让利润奔跑。
4. 抓错快砍双重防线：未脱离成本前执行 -2.0 * ATR20 硬止损及跌破 MA60 - 0.5 * ATR20 趋势证伪离场。

切换回测标的：修改下方 ASSET_ID（0=沪深300ETF，完整映射见 ASSET_MAP）。
"""

from jqdata import *
import builtins
import datetime
import json
import numpy as np
import pandas as pd

ASSET_ID = 0
ASSET_MAP = {
    0: ('510300.XSHG', '沪深300ETF'),
    1: ('510050.XSHG', '上证50ETF'),
    2: ('510500.XSHG', '中证500ETF'),
    3: ('512100.XSHG', '中证1000ETF'),
    4: ('159915.XSHE', '创业板ETF'),
    5: ('512890.XSHG', '红利低波ETF'),
    6: ('512880.XSHG', '证券ETF'),
    7: ('512480.XSHG', '半导体ETF'),
    8: ('515030.XSHG', '新能源车ETF'),
    9: ('518880.XSHG', '黄金ETF'),
    10: ('513100.XSHG', '纳指ETF'),
    11: ('159985.XSHE', '豆粕ETF'),
}
SUMMARY_DATE = datetime.date(2026, 11, 27)
BENCHMARK_CODE = '000300.XSHG'
BREAKOUT_WIN = 20
MA_SLOW = 60
TRAIL_ATR_MULT = 4.0
HARD_STOP_ATR = 2.0
PYRAMID_STEP_ATR = 0.8
RISK_BUDGET_CAP = 0.035
CASH_BUFFER_RATIO = 0.005
LOT_SIZE = 100
MIN_TRADE_VALUE = 2000.0


def initialize(context):
    set_option('avoid_future_data', True)
    set_option('use_real_price', True)
    set_benchmark(BENCHMARK_CODE)
    set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=0.0002,
                             close_commission=0.0002, close_today_commission=0,
                             min_commission=5.0), type='fund')
    set_slippage(PriceRelatedSlippage(0.001), type='fund')
    log.set_level('order', 'error')
    log.set_level('system', 'error')
    g.target_etf, g.target_name = ASSET_MAP[ASSET_ID]
    g.active_start_dt = None
    g.summary_done = False
    reset_position()
    run_daily(rebalance, time='open')
    run_daily(after_close_summary, time='after_close')


def reset_position():
    g.bars_held = 0
    g.batches = []
    g.stage = 0
    g.entry_dt = None
    g.campaign_buy_cost = 0.0
    g.sell_proceeds = 0.0
    g.exit_reason = None


def buy(context, quote, shares_held, target, stage):
    p = context.portfolio
    price = quote.last_price
    budget = p.available_cash - p.total_value * CASH_BUFFER_RATIO
    budget = min(budget - 5.0, budget / 1.0002) / 1.001
    value = min(target - shares_held * price, budget)
    shares = int(value / price / LOT_SIZE) * LOT_SIZE
    if shares * price < MIN_TRADE_VALUE or not np.isfinite(quote.day_open) or quote.day_open <= 0:
        return
    cash_before = p.available_cash
    fill = order(g.target_etf, shares)
    if fill is not None and fill.filled > 0:
        g.campaign_buy_cost += cash_before - p.available_cash
        g.batches.append(dict(shares=int(fill.filled), fill_ratio=float(fill.price / quote.day_open),
                              bars_ago=0))
        g.stage = stage
        if g.entry_dt is None:
            g.entry_dt = context.current_dt.date()


def sell(context, pos, reason, avg):
    g.exit_reason = reason
    if pos.closeable_amount <= 0:
        return
    cash_before = context.portfolio.available_cash
    fill = order(g.target_etf, -pos.closeable_amount)
    if fill is None or fill.filled <= 0:
        return
    g.sell_proceeds += context.portfolio.available_cash - cash_before
    pos = context.portfolio.positions[g.target_etf] if g.target_etf in context.portfolio.positions else None
    if pos is None or pos.total_amount == 0:
        pnl = g.sell_proceeds - g.campaign_buy_cost
        net_ret = 100.0 * pnl / g.campaign_buy_cost
        log.info('CAMPAIGN_EXIT|asset_id=%d|code=%s|entry_dt=%s|exit_dt=%s|bars=%d|stage=%d|ret_pct=%.2f|reason=%s|net_ret_pct=%.10f|pnl_cny=%.8f|buy_cost=%.8f|sell_net=%.8f|adj_fill_ret_pct=%.8f' %
                 (ASSET_ID, g.target_etf, g.entry_dt, context.current_dt.date(), g.bars_held,
                  g.stage, net_ret, reason, net_ret, pnl, g.campaign_buy_cost,
                  g.sell_proceeds, 100.0 * (fill.price / avg - 1.0)))
        reset_position()


def rebalance(context):
    today = context.current_dt.date()
    info = get_security_info(g.target_etf)
    if info is None or today < info.start_date or today > info.end_date:
        return
    quote = get_current_data()[g.target_etf]
    if quote.paused:
        return
    pos = context.portfolio.positions[g.target_etf] if g.target_etf in context.portfolio.positions else None
    held = pos.total_amount if pos is not None else 0
    if held:
        g.bars_held += 1
        for batch in g.batches:
            batch['bars_ago'] += 1
    price = quote.last_price
    if not np.isfinite(price) or price <= 0 or not quote.low_limit < price < quote.high_limit:
        return
    need_bars = max(95, g.bars_held + 25, MA_SLOW + 10, BREAKOUT_WIN + 5)
    hist = attribute_history(g.target_etf, need_bars, '1d', ['open', 'high', 'low', 'close', 'volume'],
                             skip_paused=True, df=False, fq='pre')
    o, h, l, c, v = (hist[key] for key in ('open', 'high', 'low', 'close', 'volume'))
    required = max(MA_SLOW + 6, BREAKOUT_WIN + 1, 21, g.bars_held + 20)
    if len(c) < required or not builtins.all(np.isfinite(x[-required:]).all() for x in (o, h, l, c, v)):
        return
    if g.active_start_dt is None:
        g.active_start_dt = today
    close = float(c[-1])
    high_n = float(np.max(h[-(BREAKOUT_WIN + 1):-1]))
    slow = float(np.mean(c[-MA_SLOW:]))
    rising = slow >= float(np.mean(c[-(MA_SLOW + 5):-5]))
    tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    atr = float(np.mean(tr[-20:]))
    vol = float(np.mean(v[-21:-1]))
    ratio1 = v[-1] / vol if vol > 0 else 1.0
    core_entry = close > high_n and close > slow and (rising or ratio1 >= 1.50)
    target = context.portfolio.total_value * (1.0 - CASH_BUFFER_RATIO)
    if RISK_BUDGET_CAP > 0 and atr > 0:
        target *= min(1.0, RISK_BUDGET_CAP / (HARD_STOP_ATR * atr / close))
    if not held:
        if core_entry:
            buy(context, quote, 0, target * 0.5, 1)
        return
    costs = [float(o[-b['bars_ago']]) * b['fill_ratio'] for b in g.batches]
    avg = (builtins.sum(px * b['shares'] for px, b in zip(costs, g.batches)) /
           builtins.sum(b['shares'] for b in g.batches))
    reason = g.exit_reason
    if reason is None:
        L = len(c)
        ratchet_trail = max(float(h[idx]) - TRAIL_ATR_MULT * float(np.mean(tr[idx - 20:idx]))
                            for idx in range(L - g.bars_held, L))
        hard_stop = avg - HARD_STOP_ATR * atr
        active_stop = max(hard_stop, ratchet_trail)
        if close <= active_stop:
            reason = 'CHANDELIER_TRAIL' if ratchet_trail >= hard_stop else 'HARD_STOP_2N'
        elif ratchet_trail < avg and close < slow - 0.5 * atr:
            reason = 'TREND_FAIL_MA60'
    if reason:
        sell(context, pos, reason, avg)
        return
    if g.stage == 1 and close >= costs[0] + PYRAMID_STEP_ATR * atr and close > slow:
        buy(context, quote, held, target, 2)


def bh_metrics(prices, start):
    dates = prices.index
    first = dates.searchsorted(pd.Timestamp(start))
    values = prices.values[first - 1:]
    returns = values[1:] / values[:-1] - 1.0
    cum = float(values[-1] / values[0] - 1.0)
    ann = (1.0 + cum) ** (252.0 / len(returns)) - 1.0
    vol = float(np.std(returns, ddof=1) * np.sqrt(252)) if len(returns) > 1 else 0.0
    drawdowns = 1.0 - values / np.maximum.accumulate(values)
    trough = int(np.argmax(drawdowns))
    dd = float(drawdowns[trough])
    peak = int(np.flatnonzero(values[:trough + 1] == np.max(values[:trough + 1]))[-1])
    window = [str(dates[first - 1 + i].date()) for i in (peak, trough)] if dd else None
    return dict(start=str(dates[first].date()), end=str(dates[-1].date()), days=len(returns),
                base_date=str(dates[first - 1].date()), cum_ret=cum, ann_ret=ann,
                ann_vol=vol, max_dd=dd, dd_window=window,
                sharpe_rf2=float((np.mean(returns) - (1.02 ** (1.0 / 252) - 1)) * 252 / vol) if vol else None,
                calmar=ann / dd if dd else None)


def after_close_summary(context):
    today = context.current_dt.date()
    if today < SUMMARY_DATE or g.active_start_dt is None or g.summary_done:
        return
    code = g.target_etf
    start = g.active_start_dt
    df_bh = get_price(code, start_date=start, end_date=today, frequency='1d',
                      fields=['close'], skip_paused=True, fq='pre')
    prior = get_price(code, end_date=start - datetime.timedelta(days=1), count=1,
                      frequency='1d', fields=['close'], skip_paused=True, fq='pre')
    prices = pd.concat([prior['close'], df_bh['close']]).loc[:str(SUMMARY_DATE)]
    common = max(start, datetime.date(2020, 1, 2))
    summary = dict(code=code, active_start_dt=str(start), active_full=bh_metrics(prices, start),
                   common_2020_2026=bh_metrics(prices, common))
    yearly = {}
    for year in range(start.year, SUMMARY_DATE.year + 1):
        annual = bh_metrics(prices.loc[:'%d-12-31' % year], max(start, datetime.date(year, 1, 1)))
        yearly[str(year)] = dict(cum_ret=annual['cum_ret'], max_dd=annual['max_dd'])
    log.info('ETF_BH_SUMMARY|' + json.dumps(summary, separators=(',', ':')))
    log.info('ETF_BH_YEARLY|' + json.dumps(yearly, separators=(',', ':')))
    pos = context.portfolio.positions[code] if code in context.portfolio.positions else None
    if pos is not None and pos.total_amount > 0:
        value = float(pos.value)
        pnl = g.sell_proceeds + value - g.campaign_buy_cost
        campaign = dict(code=code, entry_dt=str(g.entry_dt), mark_dt=str(today), stage=g.stage,
                        bars=g.bars_held, buy_cost=g.campaign_buy_cost, market_value=value,
                        pnl_cny=pnl, net_ret_pct=100 * pnl / g.campaign_buy_cost)
        log.info('CAMPAIGN_OPEN_END|' + json.dumps(campaign, separators=(',', ':')))
    g.summary_done = True
