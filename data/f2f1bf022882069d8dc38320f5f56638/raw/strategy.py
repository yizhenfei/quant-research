# -*- coding: utf-8 -*-
"""
达利欧原版全天候策略（All Weather Portfolio）— 聚宽 A 股本土资产版

策略概述：
    基于瑞·达利欧（Ray Dalio）经典的固定权重全天候配置（All Seasons），
    全部采用 A 股场内流动性较好的本土 ETF 进行映射，按月度定期再平衡。

资产配置权重（原版经典比例）：
    - 股票       30.0% : 沪深300ETF (510300.XSHG)
    - 长期国债   40.0% : 十年国债ETF (511260.XSHG)
    - 中期国债   15.0% : 国债ETF/5年期 (511010.XSHG)
    - 黄金        7.5% : 黄金ETF (518880.XSHG)
    - 大宗商品    7.5% : 豆粕ETF (159985.XSHE) + 有色ETF (159980.XSHE) + 能源化工ETF (159981.XSHE) 等权

推荐聚宽回测设置：
    - 回测区间：2020-01-01 至今（能源化工ETF于2020-01-17上市，首月会自动在已上市商品ETF内等权分配，次月补齐）
    - 初始资金：1,000,000 元（因国债ETF单价约100元、每手约1万元，建议初始资金 >= 20万元以降低整手误差）
    - 回测频率：天（日线）
"""

from jqdata import *
import math


# ==============================================================================
# 策略参数配置区
# ==============================================================================

# 资产大类目标权重及对应 ETF 池（同一大类内多个 ETF 默认等权分配）
ASSET_ALLOCATION = {
    'equity': {
        'weight': 0.30,
        'etfs': ['510300.XSHG'],  # 沪深300ETF (2012-05-28上市)
    },
    'long_bond': {
        'weight': 0.40,
        'etfs': ['511260.XSHG'],  # 十年国债ETF (2017-08-24上市)；若从2023-06起回测可替换为30年国债ETF 511090.XSHG
    },
    'mid_bond': {
        'weight': 0.15,
        'etfs': ['511010.XSHG'],  # 5年期国债ETF (2013-03-25上市)
    },
    'gold': {
        'weight': 0.075,
        'etfs': ['518880.XSHG'],  # 黄金ETF (2013-07-29上市)
    },
    'commodity': {
        'weight': 0.075,
        'etfs': [
            '159985.XSHE',  # 豆粕ETF (2019-12-05上市)
            '159980.XSHE',  # 有色ETF (2019-12-24上市)
            '159981.XSHE',  # 能源化工ETF (2020-01-17上市)
        ],
    },
}

# 再平衡设置
REBALANCE_MONTHDAY = 1        # 每月第几个交易日再平衡（1 = 每月首个交易日）
CASH_BUFFER_RATIO = 0.005     # 预留 0.5% 现金缓冲，防止手续费/滑点/整手取整导致资金不足
MIN_TRADE_VALUE = 1000.0      # 最小调仓金额（元），差额小于此值跳过，减少无意义微调
MIN_WEIGHT_DIFF = 0.005       # 最小权重偏离阈值（0.5%），非首次建仓时偏离小于此值不调仓

# 交易成本与基准
BENCHMARK_CODE = '000300.XSHG'
COMMISSION_RATE = 0.0002      # ETF 交易佣金（万二）
MIN_COMMISSION = 5.0          # 单笔最低佣金（元）
SLIPPAGE_RATE = 0.001         # 比例滑点（0.1%，适配不同单价的 ETF）

# 日志开关
VERBOSE_LOG = True


# ==============================================================================
# 聚宽生命周期函数
# ==============================================================================

def initialize(context):
    # 设定基准与基础回测选项
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)

    # 减少冗余订单日志
    log.set_level('order', 'error')

    # 设置 ETF（场内基金）交易成本：无印花税
    set_order_cost(
        OrderCost(
            open_tax=0,
            close_tax=0,
            open_commission=COMMISSION_RATE,
            close_commission=COMMISSION_RATE,
            close_today_commission=0,
            min_commission=MIN_COMMISSION,
        ),
        type='fund',
    )

    # 设置按价格比例计算的滑点（国债ETF单价~100元，商品ETF单价~1.5元，比例滑点更合理）
    set_slippage(PriceRelatedSlippage(SLIPPAGE_RATE), type='fund')

    # 校验大类权重总和
    total_w = sum(cfg['weight'] for cfg in ASSET_ALLOCATION.values())
    if abs(total_w - 1.0) > 1e-6:
        raise ValueError('ASSET_ALLOCATION 权重之和必须为 1.0，当前为: %.6f' % total_w)

    # 保存配置到 g 对象
    g.asset_allocation = ASSET_ALLOCATION
    g.cash_buffer_ratio = CASH_BUFFER_RATIO
    g.min_trade_value = MIN_TRADE_VALUE
    g.min_weight_diff = MIN_WEIGHT_DIFF
    g.verbose = VERBOSE_LOG
    g.initialized_positions = False

    # 每月定时再平衡（time='open' 兼容日线与分钟线回测）
    run_monthly(
        rebalance,
        monthday=REBALANCE_MONTHDAY,
        time='open',
        reference_security=BENCHMARK_CODE,
    )

    # 每日收盘后记录各类资产实际权重，方便在聚宽图表观察
    run_daily(
        record_asset_weights,
        time='after_close',
        reference_security=BENCHMARK_CODE,
    )


# ==============================================================================
# 核心再平衡逻辑
# ==============================================================================

def is_tradable_etf(code, current_dt, current_data):
    """检查 ETF 是否已上市、未停牌且有有效价格。"""
    try:
        sec_info = get_security_info(code)
    except Exception:
        return False

    if sec_info is None:
        return False

    # 检查上市/退市日期
    today = current_dt.date()
    if sec_info.start_date is not None and today < sec_info.start_date:
        return False
    if sec_info.end_date is not None and today > sec_info.end_date:
        return False

    # 检查停牌及价格有效性
    data = current_data[code]
    if data.paused:
        return False
    if data.last_price is None or math.isnan(data.last_price) or data.last_price <= 0:
        return False

    return True


def compute_target_weights(context, current_data):
    """
    计算当期每个 ETF 的目标权重：
    1. 优先在大类内部对可交易 ETF 等权分配（保证大类战略权重不失真）；
    2. 若某大类完全无可用标的，则将剩余大类权重归一化。
    """
    available_by_class = {}
    for cls_name, cfg in g.asset_allocation.items():
        valid_etfs = [
            code for code in cfg['etfs']
            if is_tradable_etf(code, context.current_dt, current_data)
        ]
        if valid_etfs:
            available_by_class[cls_name] = (cfg['weight'], valid_etfs)
        elif g.verbose:
            log.warn('[%s] 资产大类 %s 暂无可交易标的，权重将按比例分配至其余大类' % (
                context.current_dt.strftime('%Y-%m-%d'), cls_name
            ))

    active_weight_sum = sum(w for w, _ in available_by_class.values())
    if active_weight_sum <= 0:
        return {}

    investable_ratio = 1.0 - g.cash_buffer_ratio
    target_weights = {}
    for cls_name, (cls_weight, etfs) in available_by_class.items():
        normalized_cls_weight = (cls_weight / active_weight_sum) * investable_ratio
        per_etf_weight = normalized_cls_weight / len(etfs)
        for code in etfs:
            target_weights[code] = target_weights.get(code, 0.0) + per_etf_weight

    return target_weights


def rebalance(context):
    """月度定期再平衡：先卖后买，过滤微小偏离。"""
    current_data = get_current_data()
    target_weights = compute_target_weights(context, current_data)
    if not target_weights:
        log.warn('[%s] 无可交易标的，跳过本期再平衡' % context.current_dt.strftime('%Y-%m-%d'))
        return

    total_value = context.portfolio.total_value
    positions = context.portfolio.positions

    # 1. 清仓不在当前目标池中的持仓（若未停牌）
    for code in list(positions.keys()):
        if code not in target_weights and positions[code].total_amount > 0:
            if not current_data[code].paused:
                order_target_value(code, 0)
                if g.verbose:
                    log.info('清仓非目标标的: %s' % code)

    # 2. 计算目标调仓差额，区分卖出列表和买入列表
    sell_orders = []
    buy_orders = []

    for code, tgt_w in target_weights.items():
        tgt_val = total_value * tgt_w
        cur_val = positions[code].value if code in positions else 0.0
        cur_w = cur_val / total_value if total_value > 0 else 0.0
        diff_val = tgt_val - cur_val
        diff_w = abs(tgt_w - cur_w)
        last_price = current_data[code].last_price
        min_lot_value = last_price * 100.0  # A股ETF最小交易单位为1手(100股)

        # 不足1手（如国债ETF单价~110元，1手约1.1万元）跳过，避免撮合引擎报“数量不能小于100”
        if abs(diff_val) < min_lot_value:
            continue

        # 非首次建仓时，过滤微小偏离，减少无意义换手
        if g.initialized_positions and (
            abs(diff_val) < g.min_trade_value or diff_w < g.min_weight_diff
        ):
            continue

        if diff_val < 0:
            sell_orders.append((code, tgt_val, diff_val))
        elif diff_val > 0:
            buy_orders.append((code, tgt_val, diff_val))

    # 3. 先执行卖出（按卖出金额从大到小），释放可用现金
    sell_orders.sort(key=lambda x: x[2])
    for code, tgt_val, _ in sell_orders:
        data = current_data[code]
        if data.last_price <= data.low_limit:
            continue  # 跌停不卖
        order_target_value(code, tgt_val)

    # 4. 再执行买入（按买入金额从大到小）
    buy_orders.sort(key=lambda x: x[2], reverse=True)
    for code, tgt_val, _ in buy_orders:
        data = current_data[code]
        if data.last_price >= data.high_limit:
            continue  # 涨停不买
        order_target_value(code, tgt_val)

    g.initialized_positions = True

    if g.verbose:
        summary = ', '.join([
            '%s:%.1f%%' % (code[:6], w * 100.0)
            for code, w in sorted(target_weights.items())
        ])
        log.info('[%s] 月度再平衡完成 | 总资产: %.0f | 目标权重: %s' % (
            context.current_dt.strftime('%Y-%m-%d'), total_value, summary
        ))


# ==============================================================================
# 监控与指标记录
# ==============================================================================

def record_asset_weights(context):
    """收盘后记录四大类资产（股/债/黄金/商品）实际仓位占比。"""
    total_value = context.portfolio.total_value
    if total_value <= 0:
        return

    positions = context.portfolio.positions
    class_values = {cls_name: 0.0 for cls_name in g.asset_allocation}

    for cls_name, cfg in g.asset_allocation.items():
        for code in cfg['etfs']:
            if code in positions:
                class_values[cls_name] += positions[code].value

    record(
        equity_pct=round(class_values['equity'] / total_value * 100.0, 2),
        bond_pct=round((class_values['long_bond'] + class_values['mid_bond']) / total_value * 100.0, 2),
        gold_pct=round(class_values['gold'] / total_value * 100.0, 2),
        commodity_pct=round(class_values['commodity'] / total_value * 100.0, 2),
    )
