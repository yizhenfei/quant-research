# jq_lint: allow-intraday
import builtins
import calendar
import datetime as dt
import json
import math
import pandas as pd
from jqdata import *

BENCHMARK = '000300.XSHG'
UNIVERSE = '000906.XSHG'
DEFENSIVE_ETF = '511880.XSHG'
WHITELIST_MAX_SIZE = 150
MIN_LISTING_DAYS = 180
MIN_ROE_TTM = 0.12
MIN_PROFIT_GROWTH = -20
MAX_DEBT_RATIO = 0.60
REPORT_AGE = 7
REPORT_WINDOW = 5
UNLOCK_BEFORE = 5
UNLOCK_AFTER = 10
HISTORY_DAYS = 22
MA_DAYS = 20
NO_PAUSE_DAYS = 5
BIAS_THRESHOLD = -0.10
VOL_SHRINK_RATIO = 0.85
CLOSE_FLOOR = 0.995
LOW_FLOOR = 0.99
SLOT_WEIGHT = 0.10
MAX_POSITIONS = 6
TAKE_PROFIT_PCT = 0.06
MAX_HOLD_DAYS = 8
COOLDOWN_DAYS = 5
PARK_THRESHOLD = 0.015
CASH_BUFFER = 0.005
STOCK_TAX = 0.0005
COMMISSION = 0.00015
MIN_COMMISSION = 5
STOCK_SLIPPAGE = 0.001
FUND_SLIPPAGE = 0.002
ETF_LOT = 100


def initialize(context):
    set_benchmark(BENCHMARK)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    log.set_level('order', 'error')
    set_order_cost(OrderCost(open_tax=0, close_tax=STOCK_TAX, open_commission=COMMISSION,
                             close_commission=COMMISSION, close_today_commission=0,
                             min_commission=MIN_COMMISSION), type='stock')
    set_slippage(PriceRelatedSlippage(STOCK_SLIPPAGE), type='stock')
    set_order_cost(OrderCost(open_tax=0, close_tax=0, open_commission=0,
                             close_commission=0, min_commission=0), type='fund')
    set_slippage(FixedSlippage(FUND_SLIPPAGE), ref=DEFENSIVE_ETF)
    g.month = None
    g.whitelist = []
    g.unlocks = {}
    g.reports = {}
    g.day = 0
    g.cooldown = {}
    g.hold_days = {}
    g.entries = {}
    g.closed_trades = []
    g.previous_positions = {}
    g.previous_cash = None
    g.summary_logged = False
    g.weights = []
    g.counts = [0] * (MAX_POSITIONS + 1)
    run_daily(prepare, time='before_open')
    run_daily(rebalance_open, time='09:30')
    run_daily(check_intraday_tp, time='14:50')
    run_daily(after_close, time='after_close')


def stocks(context):
    return [s for s, p in context.portfolio.positions.items()
            if s != DEFENSIVE_ETF and p.total_amount > 0]


def as_date(value):
    return pd.Timestamp(value).date()


def shift_year(day, years):
    year = day.year + years
    return day.replace(year=year, day=min(day.day, calendar.monthrange(year, day.month)[1]))


def event_dates(table, field, first, last, prev):
    events = {}
    # Keyset pagination preserves all records even under the finance API row cap.
    last_id = 0
    while True:
        q = query(table.id, table.code, field).filter(
            table.code.in_(g.whitelist), table.pub_date <= prev, field >= first,
            field <= last, table.id > last_id).order_by(table.id.asc()).limit(1000)
        rows = finance.run_query(q)
        for _, code, value in rows.itertuples(index=False, name=None):
            events.setdefault(code, set()).add(as_date(value))
        if len(rows) < 1000:
            return events
        last_id = int(rows.id.iloc[-1])


def prepare(context):
    today = context.current_dt.date()
    prev = context.previous_date
    g.day += 1
    for s in stocks(context):
        g.hold_days[s] += 1
    if g.month == (today.year, today.month):
        return
    g.month = (today.year, today.month)
    universe = get_index_stocks(UNIVERSE, date=prev)
    info = get_all_securities(['stock'], date=prev)
    flags = get_extras('is_st', universe, start_date=prev, end_date=prev)
    snap = get_current_data()
    pool = [s for s in universe if s in info.index and not flags[s].iloc[-1]
            and '退' not in snap[s].name and 'ST' not in snap[s].name.upper()
            and (prev - as_date(info.loc[s, 'start_date'])).days >= MIN_LISTING_DAYS]
    q = query(valuation.code, valuation.market_cap, indicator.pubDate).filter(
        valuation.code.in_(pool), valuation.pe_ratio > 0, valuation.pb_ratio > 0,
        valuation.pb_ratio >= MIN_ROE_TTM * valuation.pe_ratio,
        indicator.roe > 0, indicator.inc_net_profit_year_on_year > MIN_PROFIT_GROWTH,
        balance.total_assets > 0, balance.total_liability <= MAX_DEBT_RATIO * balance.total_assets,
        indicator.pubDate <= prev - dt.timedelta(days=REPORT_AGE)
    ).order_by(valuation.market_cap.desc(), valuation.code.asc()).limit(WHITELIST_MAX_SIZE)
    g.whitelist = list(get_fundamentals(q, date=prev).code)
    g.unlocks, g.reports = {}, {}
    if g.whitelist:
        first = today.replace(day=1)
        following = (first + dt.timedelta(days=32)).replace(day=15)
        table = finance.STK_LIMITED_SHARES_UNLIMIT
        g.unlocks = event_dates(table, table.actual_unlimited_date, first - dt.timedelta(days=7),
                                following, prev)
        table = finance.STK_INCOME_STATEMENT
        margin = dt.timedelta(days=REPORT_WINDOW)
        historic = event_dates(table, table.pub_date, shift_year(first - margin, -1),
                                shift_year(following + margin, -1), prev)
        g.reports = {s: {shift_year(d, 1) for d in dates} for s, dates in historic.items()}
    log.info('WHITELIST %s %d' % (today, len(g.whitelist)))


def history(codes, prev, count, fields):
    return get_price(codes, end_date=prev, count=count, frequency='daily', fields=fields,
                     fq='pre', skip_paused=False, panel=False)


def candidates(context, snap, held):
    today = context.current_dt.date()
    pool = []
    for s in g.whitelist:
        quote = snap[s]
        if (s in held or g.cooldown.get(s, -1) >= g.day or quote.paused or quote.is_st
                or '退' in quote.name or not quote.low_limit < quote.day_open < quote.high_limit):
            continue
        if builtins.any(-UNLOCK_BEFORE <= (d - today).days <= UNLOCK_AFTER for d in g.unlocks.get(s, ())):
            continue
        if builtins.any(abs((d - today).days) <= REPORT_WINDOW for d in g.reports.get(s, ())):
            continue
        pool.append(s)
    if not pool:
        return []
    fields = ['open', 'close', 'low', 'volume', 'paused']
    bars = history(pool, context.previous_date, HISTORY_DAYS, fields)
    signals = []
    for s, rows in bars.sort_values('time').groupby('code'):
        if len(rows) != HISTORY_DAYS or rows[fields].iloc[-MA_DAYS:].isnull().values.any():
            continue
        if (rows.paused.iloc[-NO_PAUSE_DAYS:] != 0).any():
            continue
        close, low, volume = rows.close.values, rows.low.values, rows.volume.values
        bias = close[-1] / close[-MA_DAYS:].mean() - 1
        avg = volume[-MA_DAYS:].mean()
        if (bias < BIAS_THRESHOLD and volume[-2:].mean() < VOL_SHRINK_RATIO * avg
                and volume[-1] < avg and low[-1] >= low[-2] * LOW_FLOOR
                and (close[-1] >= close[-2] * CLOSE_FLOOR or close[-1] >= rows.open.iloc[-1])):
            signals.append((bias, s))
    return [s for _, s in sorted(signals)]


def liquidate(context, s, reason):
    pos = context.portfolio.positions[s]
    before = pos.total_amount
    entry = g.entries[s]
    style = MarketOrderStyle(get_current_data()[s].low_limit) if s.startswith('688') else MarketOrderStyle()
    order_obj = order_target(s, 0, style=style)
    if not order_obj or not order_obj.filled:
        return False
    qty = abs(order_obj.filled)
    gross = qty * order_obj.price
    entry['sold'] += qty
    entry['gross'] += gross
    entry['net'] += gross - max(MIN_COMMISSION, gross * COMMISSION) - gross * STOCK_TAX
    if qty == before:
        entry.update(code=s, exit_date=str(context.current_dt.date()), exit_price=entry['gross'] / entry['sold'],
                     net_return=(entry['net'] + entry['dividend']) / entry['cost'] - 1, reason=reason, days=g.hold_days[s])
        g.closed_trades.append(entry)
        log.info('TRADE ' + json.dumps(entry, ensure_ascii=False))
        del g.entries[s], g.hold_days[s]
        g.cooldown[s] = g.day + COOLDOWN_DAYS
    return True


def park(context):
    p = context.portfolio
    if p.available_cash > p.total_value * PARK_THRESHOLD:
        quote = get_current_data()[DEFENSIVE_ETF]
        cash = p.available_cash - p.total_value * CASH_BUFFER
        if not quote.paused and cash >= ETF_LOT * (quote.last_price + FUND_SLIPPAGE):
            order_value(DEFENSIVE_ETF, cash)


def capture_distributions(context):
    # Corporate actions settle before the opening orders. Allocate the actual
    # overnight cash credit using per-position changes in carried cost.
    p = context.portfolio
    if g.previous_cash is None:
        return
    credits = {}
    for s, (old_qty, old_cost) in g.previous_positions.items():
        if s not in p.positions:
            continue
        position = p.positions[s]
        qty = position.total_amount
        if not qty:
            continue
        if s in g.entries and qty != old_qty:
            g.entries[s]['tp_basis'] *= old_qty / qty
        adjustment = old_qty * old_cost - qty * position.avg_cost
        if adjustment > 0.01:
            credits[s] = adjustment
    total = builtins.sum(credits.values())
    cash_credit = p.available_cash - g.previous_cash
    if total > 0 and cash_credit > 0.01:
        for s, amount in credits.items():
            if s in g.entries:
                g.entries[s]['dividend'] += cash_credit * amount / total


def rebalance_open(context):
    p = context.portfolio
    snap = get_current_data()
    capture_distributions(context)
    held = stocks(context)
    if held:
        prior = history(held, context.previous_date, 1, ['close']).set_index('code')
        for s in held:
            quote = snap[s]
            if p.positions[s].closeable_amount <= 0 or quote.paused or not quote.day_open > quote.low_limit:
                continue
            target = g.entries[s]['tp_basis'] * (1 + TAKE_PROFIT_PCT)
            if quote.day_open >= target or (s in prior.index and prior.loc[s, 'close'] >= target):
                liquidate(context, s, 'TP_6PCT')
            elif g.hold_days[s] >= MAX_HOLD_DAYS:
                liquidate(context, s, 'TIME_8D')
    held = stocks(context)
    slots = MAX_POSITIONS - len(held)
    selected = candidates(context, snap, held)[:slots] if slots > 0 else []
    slot = p.total_value * SLOT_WEIGHT
    needed = len(selected) * (slot + max(MIN_COMMISSION, slot * COMMISSION)) - p.available_cash
    if needed > 0 and DEFENSIVE_ETF in p.positions:
        quote = snap[DEFENSIVE_ETF]
        if not quote.paused and quote.day_open > FUND_SLIPPAGE:
            lot_value = ETF_LOT * (quote.day_open - FUND_SLIPPAGE)
            amount = min(int(math.ceil(needed / lot_value)) * ETF_LOT,
                         p.positions[DEFENSIVE_ETF].closeable_amount)
            if amount > 0:
                order(DEFENSIVE_ETF, -amount)
    for s in selected:
        cash = min(slot, (p.available_cash - MIN_COMMISSION) / (1 + COMMISSION))
        lot_min = 200 if s.startswith('688') else 100
        if cash < lot_min * snap[s].day_open * (1 + STOCK_SLIPPAGE):
            continue
        style = MarketOrderStyle(snap[s].high_limit) if s.startswith('688') else MarketOrderStyle()
        obj = order_value(s, cash, style=style)
        if obj and obj.filled:
            gross = obj.price * obj.filled
            g.entries[s] = dict(name=snap[s].name, entry_date=str(context.current_dt.date()),
                                entry_price=obj.price, tp_basis=obj.price, dividend=0., quantity=obj.filled,
                                cost=gross + max(MIN_COMMISSION, gross * COMMISSION),
                                sold=0, gross=0., net=0.)
            g.hold_days[s] = 0
    park(context)


def check_intraday_tp(context):
    snap = get_current_data()
    sold = False
    for s in stocks(context):
        q = snap[s]
        if (context.portfolio.positions[s].closeable_amount > 0 and not q.paused
                and q.last_price > q.low_limit
                and q.last_price >= g.entries[s]['tp_basis'] * (1 + TAKE_PROFIT_PCT)):
            sold = liquidate(context, s, 'TP_6PCT_INTRADAY') or sold
    if sold:
        park(context)


def after_close(context):
    held = stocks(context)
    weight = builtins.sum(context.portfolio.positions[s].value for s in held) / context.portfolio.total_value
    g.weights.append(weight)
    g.counts[len(held)] += 1
    record(stock_count=len(held), stock_weight=weight)
    g.previous_cash = context.portfolio.available_cash
    g.previous_positions = {s: (p.total_amount, p.avg_cost)
                            for s, p in context.portfolio.positions.items() if p.total_amount}
    if context.current_dt.date() == as_date(context.run_params.end_date):
        on_strategy_end(context)


def mean(values):
    return builtins.sum(values) / len(values) if values else None


def trade_stats(trades):
    returns = [t['net_return'] for t in trades]
    return dict(count=len(trades), win_rate=mean([r > 0 for r in returns]), mean_net_return=mean(returns))


def on_strategy_end(context):
    if g.summary_logged:
        return
    g.summary_logged = True
    trades = g.closed_trades
    summary = trade_stats(trades)
    summary.update(mean_hold_days=mean([t['days'] for t in trades]),
                   TP=trade_stats([t for t in trades if t['reason'].startswith('TP')]),
                   TIME_8D=trade_stats([t for t in trades if t['reason'] == 'TIME_8D']),
                   mean_stock_weight=mean(g.weights), stock_count_distribution=dict(enumerate(g.counts)),
                   zero_stock_fraction=g.counts[0] / len(g.weights) if g.weights else None)
    log.info('SUMMARY ' + json.dumps(summary))
