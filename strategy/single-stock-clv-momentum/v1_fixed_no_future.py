# -*- coding: utf-8 -*-
"""
V1 无未来函数修复版：国机精工(002046.XSHE) CLV 5日量价分位数策略
修复项：
1. 开启 set_option('avoid_future_data', True)
2. 明确日频开盘触发 run_daily(trade, time='open')，避免 every_bar 在分钟频下语义错乱
3. get_price 严格使用 end_date=context.previous_date，杜绝开盘偷看当日收盘价
4. 修复一字板处理：high == low 时按 close vs pre_close 判定 +1 / -1，而非计为 0
5. 基准设为 002046.XSHE，直接对比买入持有；其余参数与费率保持与原版一致，严格控制变量
"""

import numpy as np
import pandas as pd


def initialize(context):
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)

    g.stock = '002046.XSHE'  # 国机精工
    set_benchmark(g.stock)

    # 保持与原版一致的核心参数
    g.lookback = 30
    g.buy_percentile = 70
    g.sell_percentile = 30
    g.stop_loss = 0.08
    g.use_trend_filter = False

    g.factor_history = []
    run_daily(trade, time='open')


def get_main_force_factor(stock, context):
    """
    基于截至前一交易日收盘的近 5 个交易日日线，计算成交额加权 CLV（万元）。
    """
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
                # 一字板按涨跌方向计为 +1 / -1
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

    g.factor_history.append(factor)
    if len(g.factor_history) > g.lookback:
        g.factor_history.pop(0)

    current_position = context.portfolio.positions[stock].amount

    # ---------- 止损检查 ----------
    if current_position > 0:
        avg_cost = context.portfolio.positions[stock].avg_cost
        if avg_cost > 0:
            loss_ratio = (current_price / avg_cost) - 1.0
            if loss_ratio <= -g.stop_loss:
                if current_price > data.low_limit:
                    order_target(stock, 0)
                return

    # ---------- 趋势过滤（与原版保持关闭）----------
    trend_ok = True

    # ---------- 分位数信号 ----------
    if len(g.factor_history) >= 20:
        buy_threshold = np.percentile(g.factor_history, g.buy_percentile)
        sell_threshold = np.percentile(g.factor_history, g.sell_percentile)

        if factor > buy_threshold and trend_ok and current_position == 0:
            # 涨停开盘不追单
            if current_price < data.high_limit:
                cash = context.portfolio.available_cash
                if cash > 0:
                    order_value(stock, cash)
        elif factor < sell_threshold and current_position > 0:
            # 跌停开盘无法卖出时跳过
            if current_price > data.low_limit:
                order_target(stock, 0)
