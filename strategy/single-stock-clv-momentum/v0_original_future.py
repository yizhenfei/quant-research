# -*- coding: utf-8 -*-
"""
V0 原版对照（含未来函数）：国机精工(002046.XSHE) CLV 5日量价分位数策略
说明：严格保留原帖核心逻辑（未开启 avoid_future_data，get_price 使用 end_date=context.current_dt），
仅将基准设为 002046.XSHE 以便直接对比“买入持有国机精工”。
"""

import numpy as np
import pandas as pd


def initialize(context):
    g.stock = '002046.XSHE'  # 国机精工
    set_benchmark(g.stock)

    # 原版策略参数
    g.lookback = 30
    g.buy_percentile = 70
    g.sell_percentile = 30
    g.stop_loss = 0.08
    g.use_trend_filter = False

    g.factor_history = []
    run_daily(trade, time='every_bar')


def get_main_force_factor(stock, context):
    try:
        df = get_price(
            stock,
            end_date=context.current_dt,
            frequency='daily',
            fields=['high', 'low', 'close', 'volume', 'money'],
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
            money = df['money'].iloc[i]

            if high == low:
                continue
            buy_ratio = (close - low) / (high - low)
            sell_ratio = (high - close) / (high - low)
            main_net += money * (buy_ratio - sell_ratio)

        return main_net / 10000.0
    except Exception as e:
        log.warn('计算主力强度异常: %s' % str(e))
        return None


def trade(context):
    stock = g.stock
    current_data = get_current_data()
    current_price = current_data[stock].last_price

    if current_data[stock].paused or current_data[stock].is_st:
        return

    factor = get_main_force_factor(stock, context)
    if factor is None:
        return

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
                order_target(stock, 0)
                return

    if len(g.factor_history) >= 20:
        buy_threshold = np.percentile(g.factor_history, g.buy_percentile)
        sell_threshold = np.percentile(g.factor_history, g.sell_percentile)

        if factor > buy_threshold and current_position == 0:
            cash = context.portfolio.available_cash
            if cash > 0:
                order_value(stock, cash)
        elif factor < sell_threshold and current_position > 0:
            order_target(stock, 0)
