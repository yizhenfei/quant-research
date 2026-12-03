# -*- coding: utf-8 -*-
"""
V3b 方案1严谨实盘版（分钟频）：14:50 尾盘实时合成 5日CLV + 盘中止损 + MA20趋势过滤 + 真实滑点税费
"""

import numpy as np
import pandas as pd


def initialize(context):
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_slippage(PriceRelatedSlippage(0.002))
    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0.0005,
            open_commission=0.0003,
            close_commission=0.0003,
            min_commission=5,
        ),
        type='stock',
    )

    g.stock = '002046.XSHE'  # 国机精工
    set_benchmark(g.stock)

    g.lookback = 30
    g.buy_percentile = 70
    g.sell_percentile = 30
    g.stop_loss = 0.08
    g.use_trend_filter = True
    g.trend_ma = 20

    g.factor_history = []
    g.stopped_today = False

    run_daily(before_market_open, time='before_open')
    run_daily(check_intraday_stop_loss, time='every_bar')
    run_daily(trade_close, time='14:50')


def before_market_open(context):
    g.stopped_today = False


def calc_bar_clv_money(high, low, close, pre_close, money):
    if high == low:
        if close > pre_close:
            clv = 1.0
        elif close < pre_close:
            clv = -1.0
        else:
            clv = 0.0
    else:
        clv = (2.0 * close - high - low) / (high - low)
    return money * clv


def get_realtime_5d_factor(stock, context):
    try:
        hist_df = get_price(
            stock,
            end_date=context.previous_date,
            frequency='daily',
            fields=['high', 'low', 'close', 'pre_close', 'money'],
            count=4,
            skip_paused=True,
        )
        if hist_df is None or len(hist_df) < 4:
            return None, None

        today_str = context.current_dt.strftime('%Y-%m-%d')
        intraday_df = get_price(
            stock,
            start_date=today_str + ' 09:30:00',
            end_date=context.current_dt,
            frequency='1m',
            fields=['high', 'low', 'close', 'money'],
            skip_paused=True,
        )
        if intraday_df is None or len(intraday_df) == 0:
            return None, None

        main_net = 0.0
        for i in range(len(hist_df)):
            main_net += calc_bar_clv_money(
                hist_df['high'].iloc[i],
                hist_df['low'].iloc[i],
                hist_df['close'].iloc[i],
                hist_df['pre_close'].iloc[i],
                hist_df['money'].iloc[i],
            )

        today_high = float(intraday_df['high'].max())
        today_low = float(intraday_df['low'].min())
        today_close = float(intraday_df['close'].iloc[-1])
        today_money = float(intraday_df['money'].sum())
        today_pre_close = float(hist_df['close'].iloc[-1])

        main_net += calc_bar_clv_money(
            today_high, today_low, today_close, today_pre_close, today_money
        )
        return main_net / 10000.0, today_close
    except Exception as e:
        log.warn('计算盘中5日因子异常: %s' % str(e))
        return None, None


def check_realtime_trend_ok(stock, today_close, context):
    if not g.use_trend_filter:
        return True
    df = get_price(
        stock,
        end_date=context.previous_date,
        frequency='daily',
        fields=['close'],
        count=g.trend_ma - 1,
        skip_paused=True,
    )
    if df is None or len(df) < g.trend_ma - 1:
        return False
    ma = (float(df['close'].sum()) + today_close) / float(g.trend_ma)
    return today_close > ma


def check_intraday_stop_loss(context):
    stock = g.stock
    pos = context.portfolio.positions.get(stock)
    if pos is None or pos.closeable_amount <= 0 or pos.avg_cost <= 0:
        return

    data = get_current_data()[stock]
    if data.paused:
        return

    current_price = data.last_price
    loss_ratio = (current_price / pos.avg_cost) - 1.0
    if loss_ratio <= -g.stop_loss:
        if current_price > data.low_limit:
            order_target(stock, 0)
            g.stopped_today = True


def trade_close(context):
    stock = g.stock
    data = get_current_data()[stock]
    if data.paused or data.is_st:
        return

    factor, today_close = get_realtime_5d_factor(stock, context)
    if factor is None:
        return

    has_enough_history = len(g.factor_history) >= 20
    if has_enough_history:
        buy_threshold = np.percentile(g.factor_history, g.buy_percentile)
        sell_threshold = np.percentile(g.factor_history, g.sell_percentile)

    g.factor_history.append(factor)
    if len(g.factor_history) > g.lookback:
        g.factor_history.pop(0)

    if not has_enough_history or g.stopped_today:
        return

    pos = context.portfolio.positions.get(stock)
    total_amount = pos.total_amount if pos is not None else 0
    closeable_amount = pos.closeable_amount if pos is not None else 0
    current_price = data.last_price

    if factor > buy_threshold and total_amount == 0:
        if check_realtime_trend_ok(stock, today_close, context) and current_price < data.high_limit:
            cash = context.portfolio.available_cash
            if cash > 0:
                order_value(stock, cash)
    elif factor < sell_threshold and closeable_amount > 0:
        if current_price > data.low_limit:
            order_target(stock, 0)
