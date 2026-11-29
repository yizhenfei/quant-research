# -*- coding: utf-8 -*-
"""聚宽日级回测策略：沪深 A 股申万一级行业内短期反转。

每周首个交易日开盘，用前一交易日的上市名单、申万行业和复权行情选股。
取最近 21 个交易日每天有成交且信号日非 ST 的股票，按近 20 日日均成交额
选前 800 只。每个行业取 20 日收益最低的五分之一，向下取整。
按中证 800 最近可用的历史权重快照分配行业预算，行业内等权。无入选股票
的行业保留现金。按周更换持仓，不设固定止盈止损。无法清仓时次日继续尝试。
开盘委托按前收盘价计算股数，使用预先公布的涨跌停价作为市价保护价。
"""

from jqdata import *
import math
import pandas as pd


BENCHMARK = '000906.XSHG'  # 中证 800，仅用于基准和行业配置
LOOKBACK = 20
LIQUID_UNIVERSE_SIZE = 800
BATCH_SIZE = 200
CASH_BUFFER = 0.005


class SignalDataError(ValueError):
    """历史输入缺失，本周沿用上一期持仓名单。"""


def initialize(context):
    set_benchmark(BENCHMARK)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    # 成交明细保存在交易记录，日志保留全部委托警告和错误。
    log.set_level('order', 'warning')
    # 股票税费按聚宽回测引擎设置，另设比例滑点。
    set_slippage(PriceRelatedSlippage(0.001), type='stock')
    g.selected = None
    run_daily(on_open, time='open', reference_security=BENCHMARK)


def liquid_stock_returns(signal_date):
    listed = get_all_securities(types=['stock'], date=signal_date)
    stocks = sorted(code for code in listed.index if code.endswith(('.XSHG', '.XSHE')))
    days = pd.DatetimeIndex(get_trade_days(end_date=signal_date, count=LOOKBACK + 1))
    if not stocks or len(days) != LOOKBACK + 1 or days[-1].date() != signal_date:
        raise SignalDataError('上市名单或交易日历不完整')

    frames = []
    for start in range(0, len(stocks), BATCH_SIZE):
        batch = stocks[start:start + BATCH_SIZE]
        bars = get_price(batch, end_date=signal_date, count=len(days), frequency='daily',
                         fields=['close', 'money'], fq='pre', skip_paused=False, panel=False)
        st = get_extras('is_st', batch, start_date=signal_date, end_date=signal_date, df=True)
        if bars is None or bars.empty or st is None or st.empty:
            raise SignalDataError('缺少行情或历史 ST 数据')
        if pd.Timestamp(st.index[-1]).date() != signal_date:
            raise SignalDataError('ST 数据日期不匹配')
        bars = bars.copy()
        bars['time'] = pd.to_datetime(bars['time']).dt.normalize()
        closes = bars.pivot(index='time', columns='code', values='close').reindex(days)
        money = bars.pivot(index='time', columns='code', values='money').reindex(days)
        eligible = (closes > 0).all() & (money > 0).all() & st.iloc[-1].reindex(closes.columns).eq(False)
        scores = pd.DataFrame({
            'return_20d': closes.iloc[-1] / closes.iloc[0] - 1,
            'avg_money': money.iloc[-LOOKBACK:].mean(),
        })
        frames.append(scores.loc[eligible])

    scores = pd.concat(frames)
    if scores.empty:
        raise SignalDataError('无可用的历史收益和成交额')
    # 同成交额时按股票代码打破平局，保证重复运行的结果一致。
    scores = scores.sort_index().sort_values('avg_money', ascending=False, kind='mergesort')
    return scores.head(LIQUID_UNIVERSE_SIZE)['return_20d']


def build_targets(signal_date):
    returns = liquid_stock_returns(signal_date)
    snapshot = get_index_weights(BENCHMARK, date=signal_date)
    if snapshot is None or snapshot.empty:
        raise SignalDataError('缺少中证 800 历史权重')
    dates = pd.to_datetime(snapshot['date'])
    if dates.isnull().any() or dates.nunique() != 1 or dates.iloc[0].date() > signal_date:
        raise SignalDataError('指数权重快照日期无效')
    benchmark = snapshot.set_index('code') if 'code' in snapshot.columns else snapshot
    weights = benchmark['weight']
    weight_sum = weights.sum()
    if (not weights.index.is_unique or weights.isnull().any()
            or (weights < 0).any() or not 98 <= weight_sum <= 102):
        raise SignalDataError('指数权重快照不完整')

    codes = sorted(set(returns.index) | set(weights.index))
    industries = {}
    for start in range(0, len(codes), BATCH_SIZE):
        batch = codes[start:start + BATCH_SIZE]
        membership = get_industry(batch, date=signal_date)
        if not membership:
            raise SignalDataError('缺少申万行业归属')
        for code in batch:
            sw = (membership.get(code) or {}).get('sw_l1') or {}
            if sw.get('industry_code'):
                industries[code] = sw['industry_code']

    industry = pd.Series(industries, dtype=object)
    budgets = (weights / weight_sum).groupby(industry).sum()
    if budgets.empty or not returns.index.isin(industry.index).any():
        raise SignalDataError('基准或候选股缺少申万一级行业')
    targets = {}
    for sector, group in returns.groupby(industry):
        count = len(group) // 5
        budget = budgets.get(sector, 0.0)
        if count and budget > 0:
            weakest = group.sort_index().sort_values(kind='mergesort').iloc[:count]
            targets.update(dict.fromkeys(weakest.index, budget / count))
    log.info('信号日 %s，权重快照 %s，候选 %d 只，入选 %d 只，行业预算覆盖 %.1f%%' %
             (signal_date, dates.iloc[0].date(), len(returns), len(targets), 100 * math.fsum(targets.values())))
    return targets


def previous_closes(codes, signal_date):
    """仅查询前一交易日收盘价，供日级回测开盘时计算目标股数。"""
    prices = {}
    codes = sorted(codes)
    for start in range(0, len(codes), BATCH_SIZE):
        bars = get_price(codes[start:start + BATCH_SIZE], end_date=signal_date,
                         count=1, frequency='daily', fields=['close'], fq='pre',
                         skip_paused=False, panel=False)
        if bars is None or bars.empty:
            raise SignalDataError('缺少调仓所需的前收盘价')
        dates = pd.to_datetime(bars['time']).dt.date
        if not dates.eq(signal_date).all() or bars['code'].duplicated().any():
            raise SignalDataError('前收盘价日期或股票记录不匹配')
        for row in bars.itertuples():
            if pd.notnull(row.close) and math.isfinite(row.close) and row.close > 0:
                prices[row.code] = float(row.close)
    if set(codes) - set(prices):
        raise SignalDataError('部分股票缺少有效前收盘价')
    return prices


def valid_quantity(code, amount, sellable=None):
    """约束单笔股数，清仓时允许一次卖出可卖余额中的零股。"""
    star = code.endswith('.XSHG') and code.startswith(('688', '689'))
    maximum = 50000 if star else 1000000
    quantity = min(maximum, max(0, int(amount)))
    if sellable is not None:
        sellable = int(sellable)
        quantity = min(quantity, sellable)
        if quantity == sellable:
            return quantity
    if star:
        return quantity if quantity >= 200 else 0
    return quantity // 100 * 100


def protection_price(quote, buying):
    # 涨跌停价在开盘前已知，日级回测无需访问当日开盘价或最新价。
    price = quote.high_limit if buying else quote.low_limit
    if quote.paused or price is None or not math.isfinite(price) or price <= 0:
        return 0.0
    return price


def submit_quantity(code, quantity, quote):
    limit = protection_price(quote, buying=quantity > 0)
    if quantity and limit:
        return order(code, quantity, style=MarketOrderStyle(limit))
    return None


def exit_unselected(context, quotes):
    positions = context.portfolio.positions
    for code in sorted(set(positions) - g.selected):
        sellable = positions[code].closeable_amount
        quantity = valid_quantity(code, sellable, sellable=sellable)
        submit_quantity(code, -quantity, quotes[code])


def rebalance(context, targets, quotes, prices):
    portfolio = context.portfolio
    invested_value = portfolio.total_value * (1 - CASH_BUFFER)
    exit_unselected(context, quotes)
    buys = []
    held_codes = set(portfolio.positions.keys())
    for code, weight in sorted(targets.items()):
        quote = quotes[code]
        if quote.paused:
            continue
        position = portfolio.positions[code] if code in held_codes else None
        held = position.total_amount if position is not None else 0
        target_shares = int(invested_value * weight / prices[code])
        delta = target_shares - held
        if delta < 0:
            sellable = position.closeable_amount
            quantity = valid_quantity(code, -delta, sellable=sellable)
            submit_quantity(code, -quantity, quote)
        elif delta > 0:
            quantity = valid_quantity(code, delta)
            limit = protection_price(quote, buying=True)
            if quantity and limit:
                buys.append((code, quantity, limit))

    if buys:
        # 先按前收盘估算整体买入比例，再逐笔按保护价检查实际可用现金。
        buffer = portfolio.total_value * CASH_BUFFER
        cash = max(0.0, portfolio.available_cash - buffer)
        required = math.fsum(quantity * prices[code] for code, quantity, _ in buys)
        scale = min(1.0, cash / required)
        for code, desired, limit in buys:
            cash = min(cash, max(0.0, portfolio.available_cash - buffer))
            quantity = valid_quantity(code, min(desired * scale, cash / limit))
            if quantity:
                before = portfolio.available_cash
                result = submit_quantity(code, quantity, quotes[code])
                if portfolio.available_cash < before:
                    cash = max(0.0, cash - (before - portfolio.available_cash))
                elif result is not None:
                    # 引擎尚未刷新现金时，先为已提交订单预留最大买入金额。
                    cash -= quantity * limit


def on_open(context):
    signal_date = context.previous_date
    today = context.current_dt.date()
    # 两个相邻交易日跨自然周时调仓，覆盖周一休市及跨年情形。
    if today.isocalendar()[:2] != signal_date.isocalendar()[:2]:
        try:
            targets = build_targets(signal_date)
            prices = previous_closes(targets, signal_date)
        except SignalDataError as exc:
            log.warn('%s 跳过本周调仓：%s' % (signal_date, exc))
            return
        g.selected = set(targets)
        rebalance(context, targets, get_current_data(), prices)
    elif g.selected is not None:
        exit_unselected(context, get_current_data())
