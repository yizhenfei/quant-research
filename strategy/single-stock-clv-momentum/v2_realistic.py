# -*- coding: utf-8 -*-
"""
V2 严谨实盘版：无未来函数 + 真实交易成本/滑点 + MA20趋势过滤
在 V1 基础上：
1. 显式设置 A 股佣金/印花税与 0.2% 滑点
2. 历史分位数仅基于此前历史窗口计算（不含当期值）
3. 开启 20 日均线趋势过滤（前一交易日收盘价 > MA20 才允许开仓）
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
    run_daily(trade, time='open')


def get_main_force_factor(stock, context):
    try:
        df = get_price(
            stock,
            end_date=context.previous_date,
            frequency='daily',
            fields=['high', 'low', 'close', 'pre_close', 'money'],
            count=5,
            skip_paused=True,
        )
        if df is None or len(df) < 5:
            return None

        main_net = 0.0
        for i in range(len(df)):
            high = df['high'].iloc[i]
            low = df['low'].iloc[i]
            close = df['close'].iloc[i]
            pre_close = df['pre_close'].iloc[i]
            money = df['money'].iloc[i]

            if high == low:
                if close > pre_close:
                    clv = 1.0
                elif close < pre_close:
                    clv = -1.0
                else:
                    clv = 0.0
            else:
                clv = (2.0 * close - high - low) / (high - low)

            main_net += money * clv

        return main_net / 10000.0
    except Exception as e:
        log.warn('计算主力强度异常: %s' % str(e))
        return None


def check_trend_ok(stock, context):
    if not g.use_trend_filter:
        return True
    df = get_price(
        stock,
        end_date=context.previous_date,
        frequency='daily',
        fields=['close'],
        count=g.trend_ma,
        skip_paused=True,
    )
    if df is None or len(df) < g.trend_ma:
        return False
    ma = df['close'].mean()
    return df['close'].iloc[-1] > ma


def trade(context):
    stock = g.stock
    current_data = get_current_data()
    data = current_data[stock]
    current_price = data.last_price

    if data.paused or data.is_st:
        return

    factor = get_main_force_factor(stock, context)
    if factor is None:
        return

    # 先用纯历史窗口计算阈值（不混入当期值），再更新窗口
    has_enough_history = len(g.factor_history) >= 20
    if has_enough_history:
        buy_threshold = np.percentile(g.factor_history, g.buy_percentile)
        sell_threshold = np.percentile(g.factor_history, g.sell_percentile)

    g.factor_history.append(factor)
    if len(g.factor_history) > g.lookback:
        g.factor_history.pop(0)

    current_position = context.portfolio.positions[stock].amount

    # 止损检查
    if current_position > 0:
        avg_cost = context.portfolio.positions[stock].avg_cost
        if avg_cost > 0:
            loss_ratio = (current_price / avg_cost) - 1.0
            if loss_ratio <= -g.stop_loss:
                if current_price > data.low_limit:
                    order_target(stock, 0)
                return

    if not has_enough_history:
        return

    if factor > buy_threshold and current_position == 0:
        if check_trend_ok(stock, context) and current_price < data.high_limit:
            cash = context.portfolio.available_cash
            if cash > 0:
                order_value(stock, cash)
    elif factor < sell_threshold and current_position > 0:
        if current_price > data.low_limit:
            order_target(stock, 0)
