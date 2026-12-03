# -*- coding: utf-8 -*-
"""大类资产 ETF 动量轮动 v1（日频）。使用截至昨日的日线产生信号，在调仓日开盘执行。"""

from jqdata import *
import numpy as np


OFFENSIVE_ETFS = (
    '159915.XSHE',  # 创业板ETF
    '588000.XSHG',  # 科创50ETF
    '510500.XSHG',  # 中证500ETF
    '512100.XSHG',  # 中证1000ETF
    '512880.XSHG',  # 证券ETF
    '512480.XSHG',  # 半导体ETF
    '515030.XSHG',  # 新能源车ETF
)
DEFENSIVE_ETFS = (
    '511010.XSHG',  # 国债ETF
    '511260.XSHG',  # 十年国债ETF
    '511090.XSHG',  # 30年国债ETF
    '518880.XSHG',  # 黄金ETF
    '512890.XSHG',  # 红利低波ETF
    '513100.XSHG',  # 纳指ETF
    '513500.XSHG',  # 标普500ETF
)
CASH_ETF = '511880.XSHG'  # 银华日利
LOOKBACK_DAYS = 20
MIN_SCORE = 0.0
TOP_K = 2
REBALANCE_FREQ = 'weekly'
CASH_BUFFER_RATIO = 0.005
MIN_TRADE_VALUE = 2000.0
COMMISSION_RATE = 0.0002
MIN_COMMISSION = 5.0
SLIPPAGE_RATE = 0.001
LOT_SIZE = 100


def initialize(context):
    set_option('avoid_future_data', True)
    set_option('use_real_price', True)
    set_benchmark('000300.XSHG')
    set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=COMMISSION_RATE,
                             close_commission=COMMISSION_RATE, close_today_commission=0,
                             min_commission=MIN_COMMISSION), type='fund')
    set_slippage(PriceRelatedSlippage(SLIPPAGE_RATE), type='fund')
    set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=0, close_commission=0,
                             close_today_commission=0, min_commission=0), type='fund', ref=CASH_ETF)
    set_slippage(FixedSlippage(0.0), type='fund', ref=CASH_ETF)

    if REBALANCE_FREQ == 'weekly':
        run_weekly(rebalance, weekday=1, time='open', force=False)
    elif REBALANCE_FREQ == 'daily':
        run_daily(rebalance, time='open')
    else:
        raise ValueError("REBALANCE_FREQ 只支持 'weekly' 或 'daily'")


def momentum_score(closes):
    """用带截距的一元回归计算年化斜率收益与 R² 的乘积。"""
    closes = np.asarray(closes, dtype=float)
    if closes.size != LOOKBACK_DAYS or not np.all(np.isfinite(closes)) or np.any(closes <= 0):
        return np.nan
    if np.ptp(closes) == 0:
        return 0.0

    x = np.arange(LOOKBACK_DAYS, dtype=float)
    x -= x.mean()
    y = np.log(closes)
    y -= y.mean()
    slope = np.dot(x, y) / np.dot(x, x)
    residual = y - slope * x
    r2 = np.clip(1.0 - np.dot(residual, residual) / np.dot(y, y), 0.0, 1.0)
    return np.expm1(slope * 250) * r2


def tradable(quote):
    price = quote.last_price
    return (not quote.paused and price is not None and np.isfinite(price)
            and price > 0 and quote.low_limit < price < quote.high_limit)


def rebalance(context):
    listed = get_all_securities(types=['fund'], date=context.current_dt.date()).index
    quotes = get_current_data()
    ranked = []
    for code in OFFENSIVE_ETFS + DEFENSIVE_ETFS:
        if code not in listed or not tradable(quotes[code]):
            continue
        history = attribute_history(code, LOOKBACK_DAYS, '1d', ['close'],
                                    skip_paused=True, df=False, fq='pre')
        score = momentum_score(history['close'])
        if np.isfinite(score) and score > MIN_SCORE:
            ranked.append((code, score))
    ranked.sort(key=lambda item: item[1], reverse=True)

    portfolio = context.portfolio
    reserve = portfolio.total_value * CASH_BUFFER_RATIO
    slot_value = (portfolio.total_value - reserve) / TOP_K
    targets = {code: slot_value for code, score in ranked[:TOP_K]}
    vacancies = TOP_K - len(targets)
    if vacancies and CASH_ETF in listed and tradable(quotes[CASH_ETF]):
        targets[CASH_ETF] = vacancies * slot_value

    # 先卖出落选持仓、减持超配部分。整手取整后再检查最小成交金额。
    for code, pos in list(portfolio.positions.items()):
        quote = quotes[code]
        if not tradable(quote):
            continue
        price = quote.last_price
        target = targets.get(code, 0.0)
        if target == 0:
            shares = pos.closeable_amount
        else:
            excess = pos.total_amount * price - target
            shares = min(pos.closeable_amount, int(excess / price / LOT_SIZE) * LOT_SIZE)
        if shares * price >= MIN_TRADE_VALUE:
            order(code, -shares)

    # 逐笔读取卖单执行后的可用现金，给滑点和佣金预留资金。
    for code, target in targets.items():
        price = quotes[code].last_price
        pos = portfolio.positions.get(code)
        held = pos.total_amount if pos is not None else 0
        budget = portfolio.available_cash - reserve
        if code != CASH_ETF:
            budget = min(budget - MIN_COMMISSION, budget / (1 + COMMISSION_RATE))
            budget /= 1 + SLIPPAGE_RATE
        buy_value = min(target - held * price, budget)
        shares = int(buy_value / price / LOT_SIZE) * LOT_SIZE
        if shares * price >= MIN_TRADE_VALUE:
            order(code, shares)
