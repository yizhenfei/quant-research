# -*- coding: utf-8 -*-
"""
达利欧全天候策略（All Weather Portfolio）— 聚宽 v4（完整协方差矩阵 · 固定风险权重版 ERC）

策略概述：
    从“固定资金权重”升级为桥水原版核心的“固定风险权重（Equal Risk Contribution, ERC）”：
    - 四大资产类别（股票、国债、黄金、大宗商品）严格各分配 25% 的风险预算（Risk Budget），
      同一大类内部各可用 ETF 等分该大类的风险预算；
    - 每月调仓日开盘前，基于截至前一日（无未来函数）的滚动 120 交易日日收益率协方差矩阵（含对角收缩保证正定），
      采用 Spinu (2013) 凸优化坐标下降法精确求解满足 RC_i = b_i 的唯一全局最优资金权重；
    - 其余交易规则、标的池、久期升级逻辑、费率滑点均与 v3 保持严格一致，便于单变量对比。

四大类目标风险权重（Risk Budget）：
    - 股票       25.0% 风险 : 沪深300ETF (510300.XSHG) + 标普500ETF (513500.XSHG) 各 12.5% 风险
    - 国债       25.0% 风险 : 升级前 10Y(511260)+5Y(511010) 各 12.5% 风险；511090满样本后升级为 30Y(511090)+10Y(511260) 各 12.5% 风险
    - 黄金       25.0% 风险 : 黄金ETF (518880.XSHG) 25.0% 风险
    - 大宗商品   25.0% 风险 : 豆粕ETF (159985.XSHE) + 有色ETF (159980.XSHE) + 能源化工ETF (159981.XSHE) 等分 25.0% 风险
"""

from jqdata import *
import math
import numpy as np


# ==============================================================================
# 策略参数配置区
# ==============================================================================

# 四大资产类别的目标【风险预算】（Risk Budget 之和 = 1.0，大类内可用标的等分风险预算）
ASSET_RISK_ALLOCATION = {
    'equity': {
        'risk_budget': 0.25,
        'etfs': [
            '510300.XSHG',  # 沪深300ETF (2012-05-28上市)
            '513500.XSHG',  # 标普500ETF (2014-01-15上市)
        ],
    },
    'bond': {
        'risk_budget': 0.25,
        'etfs': [
            '511260.XSHG',  # 十年国债ETF (2017-08-24上市)
            '511010.XSHG',  # 5年期国债ETF (2013-03-25上市)
        ],
    },
    'gold': {
        'risk_budget': 0.25,
        'etfs': ['518880.XSHG'],  # 黄金ETF (2013-07-29上市)
    },
    'commodity': {
        'risk_budget': 0.25,
        'etfs': [
            '159985.XSHE',  # 豆粕ETF (2019-12-05上市)
            '159980.XSHE',  # 有色ETF (2019-12-24上市)
            '159981.XSHE',  # 能源化工ETF (2020-01-17上市)
        ],
    },
}

# 债券久期升级设置（511090.XSHG 30年国债ETF 于 2023-06-13 上市交易）
ENABLE_DURATION_UPGRADE = True
DURATION_UPGRADE_DATE = '2023-06-01'
ULTRA_LONG_BOND_ETF = '511090.XSHG'    # 升级后长债 -> 30年国债ETF
UPGRADED_MID_BOND_ETF = '511260.XSHG'  # 升级后中债 -> 十年国债ETF（原511010自动清仓）

# 风险模型参数（严格基于前一日收盘历史数据，无未来函数）
COV_LOOKBACK_DAYS = 120       # 滚动协方差估计窗口（120个交易日 ≈ 半年）
MIN_HISTORY_DAYS = 15         # 新上市ETF进入协方差矩阵所需的最少有效日收益率天数
CORR_SHRINKAGE = 0.10         # 相关系数矩阵向单位阵收缩比例（10%，抑制样本噪声并确保严格正定）

# 再平衡设置（与 v3 保持严格一致）
REBALANCE_MONTHDAY = 1        # 每月首个交易日再平衡
CASH_BUFFER_RATIO = 0.005     # 预留 0.5% 现金缓冲
MIN_TRADE_VALUE = 1000.0      # 最小调仓金额（元）
MIN_WEIGHT_DIFF = 0.005       # 最小权重偏离阈值（0.5%）

# 交易成本与基准（与 v3 保持严格一致）
BENCHMARK_CODE = '000300.XSHG'
COMMISSION_RATE = 0.0002      # ETF 交易佣金（万二）
MIN_COMMISSION = 5.0          # 单笔最低佣金（元）
SLIPPAGE_RATE = 0.001         # 比例滑点（0.1%）

# 日志开关
VERBOSE_LOG = True


# ==============================================================================
# 聚宽生命周期函数
# ==============================================================================

def initialize(context):
    set_benchmark(BENCHMARK_CODE)
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    log.set_level('order', 'error')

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
    set_slippage(PriceRelatedSlippage(SLIPPAGE_RATE), type='fund')

    total_rb = sum(cfg['risk_budget'] for cfg in ASSET_RISK_ALLOCATION.values())
    if abs(total_rb - 1.0) > 1e-6:
        raise ValueError('ASSET_RISK_ALLOCATION 风险预算之和必须为 1.0，当前为: %.6f' % total_rb)

    g.asset_risk_allocation = ASSET_RISK_ALLOCATION
    g.enable_duration_upgrade = ENABLE_DURATION_UPGRADE
    g.duration_upgrade_date = DURATION_UPGRADE_DATE
    g.ultra_long_bond_etf = ULTRA_LONG_BOND_ETF
    g.upgraded_mid_bond_etf = UPGRADED_MID_BOND_ETF
    g.duration_upgraded = False

    g.cov_lookback_days = COV_LOOKBACK_DAYS
    g.min_history_days = MIN_HISTORY_DAYS
    g.corr_shrinkage = CORR_SHRINKAGE

    g.cash_buffer_ratio = CASH_BUFFER_RATIO
    g.min_trade_value = MIN_TRADE_VALUE
    g.min_weight_diff = MIN_WEIGHT_DIFF
    g.verbose = VERBOSE_LOG
    g.initialized_positions = False

    run_monthly(
        rebalance,
        monthday=REBALANCE_MONTHDAY,
        time='open',
        reference_security=BENCHMARK_CODE,
    )

    run_daily(
        record_asset_weights,
        time='after_close',
        reference_security=BENCHMARK_CODE,
    )


# ==============================================================================
# 风险平价（Risk Budgeting）协方差估计与凸优化求解器
# ==============================================================================

def is_listed_etf(code, current_dt):
    """检查 ETF 在当前回测日是否已上市且未退市。"""
    try:
        sec_info = get_security_info(code)
    except Exception:
        return False

    if sec_info is None:
        return False

    today = current_dt.date()
    if sec_info.start_date is not None and today < sec_info.start_date:
        return False
    if sec_info.end_date is not None and today > sec_info.end_date:
        return False

    return True


def is_tradable_etf(code, current_dt, current_data):
    """检查 ETF 当日是否可下单交易（已上市、未停牌、有有效价格）。"""
    if not is_listed_etf(code, current_dt):
        return False

    data = current_data[code]
    if data.paused:
        return False
    if data.last_price is None or math.isnan(data.last_price) or data.last_price <= 0:
        return False

    return True


def fetch_return_series(codes, end_date, lookback_days):
    """
    获取截至前一日（end_date = context.previous_date）各 ETF 的前复权日收益率序列。
    返回 dict: {code: 1D numpy array (长度 lookback_days，上市前缺失位置为 np.nan)}。
    """
    df = get_price(
        codes,
        end_date=end_date,
        count=lookback_days + 1,
        frequency='daily',
        fields=['close'],
        fq='pre',
        panel=False,
    )
    pivot = df.pivot(index='time', columns='code', values='close').sort_index()
    ret_df = pivot.pct_change().iloc[1:]

    series_map = {}
    for code in codes:
        if code in ret_df.columns:
            arr = ret_df[code].values.astype(float)
            # 过滤极端异常值或无穷值
            arr[~np.isfinite(arr)] = np.nan
            series_map[code] = arr
        else:
            series_map[code] = np.full(lookback_days, np.nan)
    return series_map


def estimate_shrunk_covariance(codes, ret_series_map, min_obs, shrinkage):
    """
    构建严格正定的日收益率协方差矩阵：
    1. 每个标的用自身全部有效样本计算波动率（避免因某只新上市ETF把全组合样本截短）；
    2. 两两用重叠有效交易日计算成对相关系数；
    3. 对相关系数矩阵做线性收缩 + 特征值下界保护，确保协方差矩阵对称正定（SPD）。
    """
    n = len(codes)
    vols = np.zeros(n)
    for i, c in enumerate(codes):
        r = ret_series_map[c]
        valid = r[~np.isnan(r)]
        vol = np.std(valid, ddof=1) if len(valid) >= 2 else 0.01
        vols[i] = max(float(vol), 1e-5)

    corr = np.eye(n)
    for i in range(n):
        ri = ret_series_map[codes[i]]
        for j in range(i + 1, n):
            rj = ret_series_map[codes[j]]
            mask = (~np.isnan(ri)) & (~np.isnan(rj))
            if int(np.sum(mask)) >= min_obs:
                xi = ri[mask]
                xj = rj[mask]
                si = np.std(xi, ddof=1)
                sj = np.std(xj, ddof=1)
                if si > 1e-8 and sj > 1e-8:
                    cij = float(np.corrcoef(xi, xj)[0, 1])
                    if np.isfinite(cij):
                        cij = max(-0.95, min(0.95, cij))
                        corr[i, j] = cij
                        corr[j, i] = cij

    # 线性收缩至单位阵，抑制小样本相关性估计误差
    corr_shrunk = (1.0 - shrinkage) * corr + shrinkage * np.eye(n)

    # 特征值修复，确保在不等长成对样本下仍严格正定
    eigvals, eigvecs = np.linalg.eigh(corr_shrunk)
    eigvals = np.maximum(eigvals, 1e-4)
    corr_psd = eigvecs @ np.diag(eigvals) @ eigvecs.T
    d_inv = 1.0 / np.sqrt(np.diag(corr_psd))
    corr_psd = corr_psd * np.outer(d_inv, d_inv)

    cov = corr_psd * np.outer(vols, vols)
    return cov


def solve_risk_budget_weights(cov, budgets, max_iter=500, tol=1e-10):
    """
    使用 Spinu (2013) 循环坐标下降法（CCD）精确求解凸风险预算问题：
        min_{x > 0} 0.5 * x^T * cov * x - sum_i b_i * ln(x_i)
    归一化 w = x / sum(x) 后严格满足：
        RC_i = w_i * (cov @ w)_i / (w^T @ cov @ w) = b_i / sum(b)
    """
    n = len(budgets)
    b = np.asarray(budgets, dtype=float)
    b = b / np.sum(b)

    # 以波动率倒数作为高质量初值
    diag_cov = np.maximum(np.diag(cov), 1e-12)
    x = b / np.sqrt(diag_cov)
    sigma_x = cov @ x

    for _ in range(max_iter):
        max_rel_change = 0.0
        for i in range(n):
            aii = diag_cov[i]
            ci = sigma_x[i] - aii * x[i]
            disc = ci * ci + 4.0 * aii * b[i]
            x_new = (-ci + math.sqrt(disc)) / (2.0 * aii)
            delta = x_new - x[i]
            if abs(delta) > 0.0:
                rel = abs(delta) / max(x[i], 1e-12)
                if rel > max_rel_change:
                    max_rel_change = rel
                x[i] = x_new
                sigma_x = sigma_x + cov[:, i] * delta
        if max_rel_change < tol:
            break

    w = x / np.sum(x)
    return w


# ==============================================================================
# 核心权重计算与月度再平衡逻辑
# ==============================================================================

def compute_target_weights(context, current_data):
    """
    计算当期每个 ETF 的风险平价目标资金权重：
    1. 筛选已上市且拥有至少 MIN_HISTORY_DAYS 天历史收益率的标的；
    2. 在每个资产大类内部等分该大类的风险预算；
    3. 基于 120 日收缩协方差矩阵求解精确满足 RC_i = b_i 的资金权重。
    """
    # 收集所有可能用到的候选标的以一次性拉取历史行情
    candidate_codes = set()
    for cfg in g.asset_risk_allocation.values():
        for c in cfg['etfs']:
            if is_listed_etf(c, context.current_dt):
                candidate_codes.add(c)

    today_str = context.current_dt.strftime('%Y-%m-%d')
    if (
        g.enable_duration_upgrade
        and today_str >= g.duration_upgrade_date
        and is_listed_etf(g.ultra_long_bond_etf, context.current_dt)
    ):
        candidate_codes.add(g.ultra_long_bond_etf)
        candidate_codes.add(g.upgraded_mid_bond_etf)

    if not candidate_codes:
        return {}

    ret_series_map = fetch_return_series(
        sorted(candidate_codes),
        end_date=context.previous_date,
        lookback_days=g.cov_lookback_days,
    )

    def has_enough_history(code):
        if code not in ret_series_map:
            return False
        arr = ret_series_map[code]
        return int(np.sum(~np.isnan(arr))) >= g.min_history_days

    # 构建当前生效的大类配置（当 511090 已满最少历史样本天数后，正式升级久期）
    allocation = {
        cls_name: {'risk_budget': cfg['risk_budget'], 'etfs': list(cfg['etfs'])}
        for cls_name, cfg in g.asset_risk_allocation.items()
    }
    if (
        g.enable_duration_upgrade
        and today_str >= g.duration_upgrade_date
        and has_enough_history(g.ultra_long_bond_etf)
        and has_enough_history(g.upgraded_mid_bond_etf)
    ):
        allocation['bond']['etfs'] = [g.ultra_long_bond_etf, g.upgraded_mid_bond_etf]
        if not g.duration_upgraded:
            g.duration_upgraded = True
            if g.verbose:
                log.info('[%s] 30Y国债ETF样本就绪，触发久期升级: 国债池 -> [%s, %s]' % (
                    today_str, g.ultra_long_bond_etf, g.upgraded_mid_bond_etf
                ))

    # 汇总每个活跃标的的目标风险预算 b_i
    etf_budgets = {}
    for cls_name, cfg in allocation.items():
        valid_etfs = [c for c in cfg['etfs'] if has_enough_history(c)]
        if valid_etfs:
            per_rb = cfg['risk_budget'] / len(valid_etfs)
            for c in valid_etfs:
                etf_budgets[c] = etf_budgets.get(c, 0.0) + per_rb
        elif g.verbose:
            log.warn('[%s] 资产大类 %s 暂无满样本标的，其风险预算按比例分摊至其余大类' % (today_str, cls_name))

    if not etf_budgets:
        return {}

    active_codes = sorted(etf_budgets.keys())
    budgets = [etf_budgets[c] for c in active_codes]
    cov = estimate_shrunk_covariance(
        active_codes,
        ret_series_map,
        min_obs=g.min_history_days,
        shrinkage=g.corr_shrinkage,
    )
    raw_weights = solve_risk_budget_weights(cov, budgets)

    investable_ratio = 1.0 - g.cash_buffer_ratio
    target_weights = {
        code: float(w) * investable_ratio
        for code, w in zip(active_codes, raw_weights)
    }
    return target_weights


def rebalance(context):
    """月度定期再平衡：先卖后买，过滤微小偏离。"""
    current_data = get_current_data()
    target_weights = compute_target_weights(context, current_data)
    if not target_weights:
        log.warn('[%s] 无可配置标的，跳过本期再平衡' % context.current_dt.strftime('%Y-%m-%d'))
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
        if not is_tradable_etf(code, context.current_dt, current_data):
            continue
        tgt_val = total_value * tgt_w
        cur_val = positions[code].value if code in positions else 0.0
        cur_w = cur_val / total_value if total_value > 0 else 0.0
        diff_val = tgt_val - cur_val
        diff_w = abs(tgt_w - cur_w)
        last_price = current_data[code].last_price
        min_lot_value = last_price * 100.0

        if abs(diff_val) < min_lot_value:
            continue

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
            continue
        order_target_value(code, tgt_val)

    # 4. 再执行买入（按买入金额从大到小）
    buy_orders.sort(key=lambda x: x[2], reverse=True)
    for code, tgt_val, _ in buy_orders:
        data = current_data[code]
        if data.last_price >= data.high_limit:
            continue
        if context.portfolio.available_cash < data.last_price * 100.0:
            continue
        order_target_value(code, tgt_val)

    g.initialized_positions = True

    if g.verbose:
        summary = ', '.join([
            '%s:%.1f%%' % (code[:6], w * 100.0)
            for code, w in sorted(target_weights.items())
        ])
        log.info('[%s] ERC风险平价再平衡 | 总资产: %.0f | 动态资金权重: %s' % (
            context.current_dt.strftime('%Y-%m-%d'), total_value, summary
        ))


# ==============================================================================
# 监控与指标记录
# ==============================================================================

def record_asset_weights(context):
    """收盘后记录四大类资产（股/债/黄金/商品）实际资金仓位占比。"""
    total_value = context.portfolio.total_value
    if total_value <= 0:
        return

    positions = context.portfolio.positions
    equity_codes = set(g.asset_risk_allocation['equity']['etfs'])
    bond_codes = (
        set(g.asset_risk_allocation['bond']['etfs'])
        | {g.ultra_long_bond_etf, g.upgraded_mid_bond_etf}
    )
    gold_codes = set(g.asset_risk_allocation['gold']['etfs'])
    commodity_codes = set(g.asset_risk_allocation['commodity']['etfs'])

    equity_val = sum(positions[c].value for c in equity_codes if c in positions)
    bond_val = sum(positions[c].value for c in bond_codes if c in positions)
    gold_val = sum(positions[c].value for c in gold_codes if c in positions)
    commodity_val = sum(positions[c].value for c in commodity_codes if c in positions)

    record(
        equity_pct=round(equity_val / total_value * 100.0, 2),
        bond_pct=round(bond_val / total_value * 100.0, 2),
        gold_pct=round(gold_val / total_value * 100.0, 2),
        commodity_pct=round(commodity_val / total_value * 100.0, 2),
    )
