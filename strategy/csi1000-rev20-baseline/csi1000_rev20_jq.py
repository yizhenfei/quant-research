# -*- coding: utf-8 -*-
"""聚宽日级回测策略：中证1000横截面20日短期反转（申万一级行业+市值中性化）五分组 Baseline。

实验设计：
1. 动态股票池：每个调仓日获取前一交易日（T-1）真实中证1000成分股（000852.XSHG）。
2. 样本清洗：剔除 ST/*ST、上市不满120个交易日次新股、T-1停牌股及过去20日停牌超3天的股票。
3. 因子处理：
   - 原始反转值：-(Close_{T-1} / Close_{T-21} - 1)（跌得越多因子值越大）
   - MAD 去极值（5倍中位数绝对偏差）
   - OLS 横截面多元线性回归：对 对数总市值 + 申万一级行业哑变量 取残差
   - Z-Score 标准化
4. 分组与调仓：按因子从小到大等分5组（GROUP_ID=1为空头端涨幅最大组，GROUP_ID=5为多头端跌幅最大组），
   组内等权配置，每 5 个交易日开盘调仓，严格遵守涨跌停、停牌与科创板手数约束。
"""

from jqdata import *
import math
import numpy as np
import pandas as pd


BENCHMARK = '000852.XSHG'       # 中证1000指数
GROUP_ID = 5                    # 测试分组编号：1, 2, 3, 4, 5（1=过去涨幅最大组, 5=过去跌幅最大组）
LOOKBACK = 20                   # 收益率回看窗口（交易日）
REBALANCE_DAYS = 5              # 调仓间隔（每5个交易日周频调仓）
NUM_GROUPS = 5                  # 五分组
MIN_LISTED_DAYS = 120           # 上市最少交易日
MAX_SUSPENDED_DAYS = 3          # 过去20个交易日内最多允许停牌天数
BATCH_SIZE = 500                # 行情批量查询大小
CASH_BUFFER = 0.005             # 现金安全垫（防止开盘高开滑点导致现金不足废单）


class SignalDataError(ValueError):
    """历史信号数据异常，跳过当期调仓。"""


def initialize(context):
    set_benchmark(BENCHMARK)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    log.set_level('order', 'warning')

    # 真实A股交易成本：买入佣金万1.5，卖出佣金万1.5 + 印花税万5，双边比例滑点合计0.1%
    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0.0005,
            open_commission=0.00015,
            close_commission=0.00015,
            close_today_commission=0,
            min_commission=5,
        ),
        type='stock',
    )
    set_slippage(PriceRelatedSlippage(0.001), type='stock')

    g.day_count = 0
    g.selected = None
    g.prev_targets = None
    g.prev_factor = None
    g.prev_closes = None
    g.turnover_list = []
    g.ic_list = []

    run_daily(on_open, time='open', reference_security=BENCHMARK)


def winsorize_mad(series, n_mad=5.0):
    med = series.median()
    mad = (series - med).abs().median()
    if pd.isnull(mad) or mad <= 1e-12:
        return series.copy()
    bound = n_mad * 1.4826 * mad
    return series.clip(lower=med - bound, upper=med + bound)


def compute_neutralized_factor(signal_date):
    # 1. 获取信号日真实中证1000成分股
    universe = sorted(get_index_stocks(BENCHMARK, date=signal_date))
    if not universe:
        raise SignalDataError('中证1000成分股为空')

    # 2. 剔除上市不满 MIN_LISTED_DAYS 个交易日的次新股
    cal_ipo = get_trade_days(end_date=signal_date, count=MIN_LISTED_DAYS)
    if len(cal_ipo) < MIN_LISTED_DAYS:
        raise SignalDataError('交易日历不足')
    ipo_cutoff = pd.Timestamp(cal_ipo[0]).date()

    sec_info = get_all_securities(types=['stock'], date=signal_date)
    valid_ipo = set(
        sec_info.index[pd.to_datetime(sec_info['start_date']).dt.date <= ipo_cutoff]
    )
    candidates = [c for c in universe if c in valid_ipo]
    if len(candidates) < NUM_GROUPS * 10:
        raise SignalDataError('次新过滤后样本不足')

    # 3. 剔除 ST/*ST 股票
    st_df = get_extras('is_st', candidates, start_date=signal_date, end_date=signal_date, df=True)
    if st_df is None or st_df.empty:
        raise SignalDataError('缺少历史 ST 数据')
    non_st = st_df.iloc[-1]
    candidates = [c for c in candidates if not bool(non_st.get(c, True))]

    # 4. 获取过去 LOOKBACK+1 个交易日复权收盘价与成交额，过滤停牌股
    days = pd.DatetimeIndex(get_trade_days(end_date=signal_date, count=LOOKBACK + 1))
    if len(days) != LOOKBACK + 1 or days[-1].date() != signal_date:
        raise SignalDataError('回看交易日序列不完整')

    close_parts = []
    money_parts = []
    for start in range(0, len(candidates), BATCH_SIZE):
        batch = candidates[start:start + BATCH_SIZE]
        bars = get_price(
            batch,
            end_date=signal_date,
            count=LOOKBACK + 1,
            frequency='daily',
            fields=['close', 'money'],
            fq='pre',
            skip_paused=False,
            panel=False,
        )
        if bars is None or bars.empty:
            raise SignalDataError('缺少历史行情数据')
        bars = bars.copy()
        bars['time'] = pd.to_datetime(bars['time']).dt.normalize()
        close_parts.append(bars.pivot(index='time', columns='code', values='close').reindex(days))
        money_parts.append(bars.pivot(index='time', columns='code', values='money').reindex(days))

    closes = pd.concat(close_parts, axis=1)
    money = pd.concat(money_parts, axis=1)

    valid_price = (closes > 0).all(axis=0) & closes.notnull().all(axis=0)
    active_signal_day = money.iloc[-1] > 0
    low_suspension = (money.iloc[-LOOKBACK:] <= 0).sum(axis=0) <= MAX_SUSPENDED_DAYS
    eligible = closes.columns[valid_price & active_signal_day & low_suspension].tolist()
    if len(eligible) < NUM_GROUPS * 10:
        raise SignalDataError('停牌过滤后有效样本不足')

    # 原始20日反转因子：过去跌得越多，raw_rev 越大
    raw_rev = -(closes.iloc[-1][eligible] / closes.iloc[0][eligible] - 1.0)
    latest_close = closes.iloc[-1][eligible]

    # 5. 获取总市值与申万一级行业
    val_parts = []
    for start in range(0, len(eligible), BATCH_SIZE):
        batch = eligible[start:start + BATCH_SIZE]
        q = query(valuation.code, valuation.market_cap).filter(valuation.code.in_(batch))
        vdf = get_fundamentals(q, date=signal_date)
        if vdf is not None and not vdf.empty:
            val_parts.append(vdf)
    if not val_parts:
        raise SignalDataError('缺少市值数据')
    val_df = pd.concat(val_parts, ignore_index=True).drop_duplicates(subset=['code']).set_index('code')

    industries = {}
    for start in range(0, len(eligible), BATCH_SIZE):
        batch = eligible[start:start + BATCH_SIZE]
        ind_map = get_industry(batch, date=signal_date) or {}
        for code in batch:
            sw = (ind_map.get(code) or {}).get('sw_l1') or {}
            if sw.get('industry_code'):
                industries[code] = sw['industry_code']

    df = pd.DataFrame({
        'raw_rev': raw_rev,
        'market_cap': val_df['market_cap'].reindex(eligible),
        'industry': pd.Series(industries).reindex(eligible),
        'close': latest_close,
    })
    df = df.dropna(subset=['raw_rev', 'market_cap', 'industry', 'close'])
    df = df[df['market_cap'] > 0]
    if len(df) < NUM_GROUPS * 10:
        raise SignalDataError('合并行业市值后样本不足')

    # 6. MAD 去极值 + 申万一级行业与对数市值 OLS 中性化 + Z-Score 标准化
    y = winsorize_mad(df['raw_rev'], n_mad=5.0)
    log_mcap = winsorize_mad(np.log(df['market_cap']), n_mad=5.0)
    mcap_std = log_mcap.std(ddof=0)
    log_mcap_z = (log_mcap - log_mcap.mean()) / (mcap_std if mcap_std > 1e-12 else 1.0)

    ind_dummies = pd.get_dummies(df['industry']).astype(float)
    X = pd.concat([log_mcap_z.rename('log_mcap'), ind_dummies], axis=1)

    beta, _, _, _ = np.linalg.lstsq(X.values, y.values, rcond=None)
    resid = pd.Series(y.values - X.values.dot(beta), index=df.index)
    r_std = resid.std(ddof=0)
    df['factor'] = (resid - resid.mean()) / (r_std if r_std > 1e-12 else 1.0)
    return df


def build_group_targets(signal_date):
    df = compute_neutralized_factor(signal_date)

    # 计算上一期因子的实现 5 日 Rank IC（纯历史事后评估，无未来函数）
    realized_ic = None
    if g.prev_factor is not None and g.prev_closes is not None:
        common = g.prev_factor.index.intersection(df.index)
        if len(common) >= 50:
            fwd_ret = df.loc[common, 'close'] / g.prev_closes.loc[common] - 1.0
            realized_ic = float(g.prev_factor.loc[common].rank().corr(fwd_ret.rank()))
            if math.isfinite(realized_ic):
                g.ic_list.append(realized_ic)

    g.prev_factor = df['factor'].copy()
    g.prev_closes = df['close'].copy()

    # 按因子值从小到大稳定排序，切分为5等份
    ordered = (
        df.assign(_code=df.index)
        .sort_values(['factor', '_code'], ascending=[True, True], kind='mergesort')
    )
    groups = np.array_split(ordered.index.tolist(), NUM_GROUPS)
    chosen = list(groups[GROUP_ID - 1])
    weight = 1.0 / len(chosen)
    targets = dict.fromkeys(chosen, weight)

    # 计算当期目标组合单边周换手率（首期建仓不计入稳态换手率均值）
    one_way_turnover = None
    if g.prev_targets is not None:
        union_codes = set(g.prev_targets.keys()) | set(targets.keys())
        one_way_turnover = 0.5 * sum(
            abs(targets.get(c, 0.0) - g.prev_targets.get(c, 0.0)) for c in union_codes
        )
        g.turnover_list.append(one_way_turnover)
    g.prev_targets = dict(targets)

    prices = df.loc[chosen, 'close'].to_dict()
    avg_to = float(np.mean(g.turnover_list)) if g.turnover_list else 0.0
    avg_ic = float(np.mean(g.ic_list)) if g.ic_list else 0.0

    record(
        weekly_turnover=(one_way_turnover * 100.0 if one_way_turnover is not None else 0.0),
        rank_ic=(realized_ic * 100.0 if realized_ic is not None else 0.0),
    )
    log.info(
        'REBAL date=%s group=G%d valid=%d hold=%d to=%s avg_to=%.2f%% ic=%s avg_ic=%.2f%%' % (
            signal_date,
            GROUP_ID,
            len(df),
            len(chosen),
            ('%.2f%%' % (100.0 * one_way_turnover)) if one_way_turnover is not None else 'INIT',
            100.0 * avg_to,
            ('%.2f%%' % (100.0 * realized_ic)) if realized_ic is not None else 'NA',
            100.0 * avg_ic,
        )
    )
    return targets, prices


def valid_quantity(code, amount, sellable=None):
    """主板100股整数倍，科创板最低200股（可1股递增）；清仓时允许卖出零股余额。"""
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
        quote = quotes[code]
        # 一字跌停或停牌无法卖出，留待后续交易日开板卖出
        if quote.paused:
            continue
        sellable = positions[code].closeable_amount
        quantity = valid_quantity(code, sellable, sellable=sellable)
        submit_quantity(code, -quantity, quote)


def rebalance(context, targets, quotes, prices):
    portfolio = context.portfolio
    invested_value = portfolio.total_value * (1.0 - CASH_BUFFER)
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
        buffer = portfolio.total_value * CASH_BUFFER
        cash = max(0.0, portfolio.available_cash - buffer)
        required = math.fsum(quantity * prices[code] for code, quantity, _ in buys)
        scale = min(1.0, cash / required) if required > 0 else 0.0
        for code, desired, limit in buys:
            cash = min(cash, max(0.0, portfolio.available_cash - buffer))
            quantity = valid_quantity(code, min(desired * scale, cash / limit))
            if quantity:
                before = portfolio.available_cash
                result = submit_quantity(code, quantity, quotes[code])
                if portfolio.available_cash < before:
                    cash = max(0.0, cash - (before - portfolio.available_cash))
                elif result is not None:
                    cash -= quantity * limit


def on_open(context):
    rebal_today = (g.day_count % REBALANCE_DAYS == 0)
    g.day_count += 1
    signal_date = context.previous_date

    if rebal_today:
        try:
            targets, prices = build_group_targets(signal_date)
        except SignalDataError as exc:
            log.warn('%s 跳过当期调仓：%s' % (signal_date, exc))
            return
        g.selected = set(targets)
        rebalance(context, targets, get_current_data(), prices)
    elif g.selected is not None:
        exit_unselected(context, get_current_data())
