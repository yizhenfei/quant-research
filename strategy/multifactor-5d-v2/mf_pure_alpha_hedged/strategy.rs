use qsuite_strategy_sdk::*;
use std::collections::{BTreeMap, BTreeSet};

const ONE_YI: i64 = 100_000_000;
const ONE_WAN: i64 = 10_000;
const MIN_TRANSFER_YUAN: i64 = 100_000;
const BPS_DENOM_I128: i128 = 10_000;
const FUT_MARGIN_RATE: f64 = 0.12;

#[derive(StrategyParams, Clone)]
struct Params {
    #[param(default = "DUAL_MA_R18", choices = ["FIXED", "DUAL_MA_R18", "VOL_TARGET"], desc = "股票预算分配模式")]
    alloc_mode: String,
    #[param(default = 9500, range = 0..=9850, desc = "FIXED模式下Alpha股票腿权重(bps，占股票子账户)")]
    alpha_weight_bps: i32,
    #[param(default = 0, range = 0..=9600, desc = "FIXED模式下防御股票腿权重(bps，占股票子账户)")]
    def_weight_bps: i32,
    #[param(default = 9500, range = 1000..=9900, desc = "股票子账户总仓位上限(bps)")]
    max_stock_util_bps: i32,
    #[param(default = "INV_VOL", choices = ["INV_VOL", "SCORE_INV_VOL", "EQUAL"], desc = "Alpha股票腿加权方式")]
    weight_mode: String,
    #[param(default = 500, range = 100..=1500, desc = "SCORE_INV_VOL下单票最大权重上限(bps)")]
    max_stock_weight_bps: i32,
    #[param(default = 80, range = 20..=150, desc = "股票执行费用缓冲(bps)")]
    cost_buffer_bps: i32,
    #[param(default = 72, range = 35..=80, desc = "期货子账户开仓保证金占用上限(%)")]
    fut_max_margin_pct: i32,
    #[param(default = 100, range = 0..=100, desc = "DUAL_MA_R18模式下闲置预算轮动至防御股比例(%)，其余留现金")]
    idle_val_share_pct: i32,
    #[param(default = 1, range = 1..=20, desc = "R18b股票目标预算平滑天数(1=即时切换, 5-10=平滑过渡防频繁换手)")]
    budget_smooth_days: usize,
    #[param(default = 12, range = 4..=30, desc = "VOL_TARGET模式下目标年化波动率(%)")]
    target_vol_pct: usize,
    #[param(default = 3000, range = 0..=9500, desc = "VOL_TARGET模式下最低仓位下限(bps)")]
    min_vol_util_bps: i32,
    #[param(default = "ALL", choices = ["ALL", "000300.SH", "000905.SH", "000906.SH", "000852.SH"], desc = "Alpha腿成分股范围约束")]
    universe_index: String,
    #[param(default = false, desc = "是否按universe_index流通市值行业权重精确配平选股")]
    match_index_sectors: bool,
    #[param(default = "NONE", choices = ["NONE", "000300.SH", "000905.SH", "000906.SH", "000852.SH"], desc = "独立行业权重配平基准指数(可在ALL全市场选股下精确配平指数行业权重)")]
    sector_match_index: String,
    #[param(default = 100, range = 0..=100, desc = "MINVAR模式下当IC/IM年化贴水深于basis_switch_pct时中小盘空头上限占比(%)，100=不限制")]
    minvar_sm_cap_pct: i32,
    #[param(default = 0, range = 0..=100, desc = "第二异构Alpha模型alpha_b占Alpha腿权重(%)")]
    alpha_b_weight_pct: i32,
    #[param(default = 0, range = 0..=50, desc = "veto排雷剔除底部百分位(%)，仅拦截新开仓")]
    veto_bottom_pct: i32,
    #[param(default = 100, range = 5..=300, desc = "Alpha腿目标持仓只数")]
    alpha_top_k: usize,
    #[param(default = 250, range = 5..=1000, desc = "Alpha腿留存缓冲上限")]
    alpha_hold_k: usize,
    #[param(default = 18, range = 1..=100, desc = "Alpha腿单一级行业最大权重(%)")]
    alpha_max_sector_pct: usize,
    #[param(default = 30, range = 5..=200, desc = "防御腿目标持仓只数")]
    def_top_k: usize,
    #[param(default = 75, range = 5..=500, desc = "防御腿留存缓冲上限")]
    def_hold_k: usize,
    #[param(default = 35, range = 1..=100, desc = "防御腿单一级行业最大权重(%)")]
    def_max_sector_pct: usize,
    #[param(default = 10, range = 1..=30, desc = "错峰滚动批次数")]
    tranches: usize,
    #[param(default = 20, range = 0..=500, desc = "Alpha腿最小流通市值(亿)")]
    alpha_min_cap_yi: i64,
    #[param(default = 3000, range = 0..=50000, desc = "Alpha腿20日均成交额门槛(万)")]
    alpha_min_amt_wan: i64,
    #[param(default = 50, range = 0..=1000, desc = "防御腿最小流通市值(亿)")]
    def_min_cap_yi: i64,
    #[param(default = 5000, range = 0..=50000, desc = "防御腿20日均成交额门槛(万)")]
    def_min_amt_wan: i64,
    #[param(default = 50, range = 0..=500, desc = "微盘软上限流通市值分界线(亿)")]
    micro_cap_yi: i64,
    #[param(default = 100, range = 0..=100, desc = "小于micro_cap_yi股票权重上限(%)，100=不限制")]
    micro_cap_max_pct: i32,
    #[param(default = 20, range = 0..=50, desc = "股票相对调仓死区(%)")]
    deadband_pct: u32,
    #[param(default = 15, range = 0..=200, desc = "股票最小绝对调仓死区(bps)")]
    min_deadband_bps: i32,
    #[param(default = "NONE", choices = ["NONE", "STATIC", "CHEAP_BASIS_STATIC", "TREND_SMART_HEDGE", "DUAL_BASIS_OVERLAY", "DUAL_IF_IC_STATIC", "OWN_INDEX_MA60", "MINVAR_IF_IC", "MINVAR_IF_IMIC", "TREND_MINVAR_IC", "TREND_MINVAR_IMIC"], desc = "股指期货对冲模式(仅IF/IH/IC/IM)")]
    hedge_mode: String,
    #[param(default = "IM_OR_IC", choices = ["IF", "IH", "IC", "IM", "IM_OR_IC"], desc = "STATIC/OWN_INDEX_MA60模式对冲品种")]
    hedge_product: String,
    #[param(default = 10000, range = 0..=15000, desc = "对冲目标Beta比例(bps)")]
    hedge_ratio_bps: i32,
    #[param(default = 65, range = 0..=100, desc = "DUAL_IF_IC_STATIC模式下IF空头名义占比(%)")]
    if_share_pct: i32,
    #[param(default = 0, range = 0..=10000, desc = "TREND_SMART_HEDGE牛市腿保留对冲比例(bps)")]
    bull_hedge_bps: i32,
    #[param(default = 5, range = 1..=25, desc = "IM_OR_IC年化贴水深于-X%时切至IF空头")]
    basis_switch_pct: usize,
    #[param(default = 10, range = 3..=25, desc = "DUAL_BASIS_OVERLAY牛市深贴水开多阈值(%)")]
    long_basis_enter_pct: usize,
    #[param(default = 6, range = 0..=20, desc = "DUAL_BASIS_OVERLAY平多阈值(%)")]
    long_basis_exit_pct: usize,
    #[param(default = 3500, range = 0..=8000, desc = "DUAL_BASIS_OVERLAY深贴水多头目标名义权重(bps，占总权益)")]
    long_fut_bps: i32,
    #[param(default = true, desc = "是否按持仓60日滚动Beta缩放对冲手数")]
    use_beta_scaling: bool,
    #[param(default = 60, range = 20..=120, desc = "滚动Beta估计窗口(交易日)")]
    beta_window: usize,
    #[param(default = 8, range = 0..=50, desc = "期货目标手数死区(%)")]
    hedge_deadband_pct: usize,
    #[param(default = 1800, range = 500..=4000, desc = "期货子账户目标权益占比(bps)")]
    fut_target_share_bps: i32,
    #[param(default = 1300, range = 500..=3500, desc = "期货子账户最低权益占比触发补水(bps)")]
    fut_min_share_bps: i32,
    #[param(default = 2400, range = 1000..=5000, desc = "期货子账户最高权益占比触发回流(bps)")]
    fut_max_share_bps: i32,
}

#[derive(Default)]
struct MfPureAlphaHedged {
    params: Params,
    alpha_book: Option<StaggeredWeightBook>,
    alpha_b_book: Option<StaggeredWeightBook>,
    def_book: Option<StaggeredWeightBook>,
    alpha_bps_hist: std::collections::VecDeque<i32>,
    def_bps_hist: std::collections::VecDeque<i32>,
    b_if_hist: std::collections::VecDeque<f64>,
    b_sm_hist: std::collections::VecDeque<f64>,
    hedge_ratio_hist: std::collections::VecDeque<i32>,
    rebal_days: usize,
    use_if_short: bool,
    in_bear_300: bool,
    in_bear_852: bool,
    in_long_basis: bool,
    sum_alpha_tot_pct: f64,
    sum_def_tot_pct: f64,
    sum_short_if_pct: f64,
    sum_short_icim_pct: f64,
    sum_long_fut_pct: f64,
    sum_held_stocks: f64,
    veto_blocked_sum: usize,
    sum_beta: f64,
    beta_days: usize,
    sum_b_if: f64,
    sum_b_sm: f64,
    minvar_days: usize,
    sum_fut_margin_ratio: f64,
    max_fut_margin_ratio: f64,
    fut_margin_days: usize,
    if_days: usize,
    icim_days: usize,
    long_fut_days: usize,
    bear_300_days: usize,
    bear_852_days: usize,
    both_bear_days: usize,
    rolls: usize,
    transfers_to_fut: usize,
    transfers_to_stock: usize,
}

fn civil_to_days(y: i32, m: u32, d: u32) -> i64 {
    let y = i64::from(y) - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u64;
    let m = u64::from(m);
    let d = u64::from(d);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + (doe as i64) - 719_468
}

fn days_between(a: DateInt, b: DateInt) -> i64 {
    let (ay, am, ad) = a.to_ymd();
    let (by, bm, bd) = b.to_ymd();
    civil_to_days(by, bm, bd) - civil_to_days(ay, am, ad)
}

fn money_to_bps(part: Money, total: Money) -> i32 {
    if part.is_none() || total.is_none() || !total.is_positive() {
        return 0;
    }
    let ratio = (part.raw() as i128 * BPS_DENOM_I128) / (total.raw() as i128);
    ratio.clamp(0, BPS_DENOM_I128) as i32
}

fn cny_mul_bps(amount: Money, bps: i32) -> Money {
    let raw = (amount.raw() as i128 * bps as i128) / BPS_DENOM_I128;
    Money::from_raw(raw.max(0) as i64, amount.currency, amount.scale)
}

fn money_yuan_to_money(yuan: i64, template: Money) -> Money {
    let factor = 10_i128.pow(u32::from(template.scale));
    let raw = (yuan as i128).saturating_mul(factor);
    Money::from_raw(raw.min(i64::MAX as i128) as i64, template.currency, template.scale)
}

fn build_filter(min_cap_yi: i64, min_amt_wan: i64) -> PoolFilter {
    let mut filter = PoolFilter::default();
    filter.security_type = Some(SecurityType::Stock);
    filter.min_list_days = 60;
    filter.exclude_star = true;
    filter.exclude_st = true;
    filter.exclude_suspended = true;
    if min_cap_yi > 0 {
        filter.min_circ_cap = Some(Money::cny_yuan(min_cap_yi.saturating_mul(ONE_YI)));
    }
    if min_amt_wan > 0 {
        filter.min_avg_amount = Some(Money::cny_yuan(min_amt_wan.saturating_mul(ONE_WAN)));
    }
    filter
}

fn rescale_to_bps(weights: &mut BTreeMap<Symbol, i32>, target_bps: i32) {
    weights.retain(|_, w| *w > 0);
    let sum: i64 = weights.values().map(|&w| i64::from(w)).sum();
    if sum <= 0 || target_bps <= 0 {
        weights.clear();
        return;
    }
    for w in weights.values_mut() {
        *w = ((i64::from(*w) * i64::from(target_bps)) / sum) as i32;
    }
    weights.retain(|_, w| *w > 0);
}

fn compute_veto_set(rows: &[FactorView], bottom_pct: i32) -> BTreeSet<Symbol> {
    if bottom_pct <= 0 || rows.is_empty() {
        return BTreeSet::new();
    }
    let mut valid: Vec<&FactorView> = rows.iter().filter(|f| f.value.is_finite()).collect();
    if valid.is_empty() {
        return BTreeSet::new();
    }
    valid.sort_by(|a, b| a.value.total_cmp(&b.value).then_with(|| a.symbol.cmp(&b.symbol)));
    let cut = ((valid.len() as u128 * bottom_pct as u128) / 100) as usize;
    valid.into_iter().take(cut.min(rows.len())).map(|f| f.symbol).collect()
}

fn update_ma60_regime(ctx: &BarOpenContext<'_>, idx_symbol: &str, state: &mut bool) {
    let idx_hist = ctx.index_history(Symbol::from_str(idx_symbol), 60);
    let closes: Vec<f64> = idx_hist
        .iter()
        .filter_map(|b| (!b.close.is_none() && b.close.to_f64() > 0.0).then(|| b.close.to_f64()))
        .collect();
    if closes.len() >= 20 {
        let last_c = *closes.last().unwrap_or(&0.0);
        let ma60 = closes.iter().sum::<f64>() / (closes.len() as f64);
        if last_c > 0.0 && ma60 > 0.0 {
            if last_c < 0.99 * ma60 {
                *state = true;
            } else if last_c > 1.01 * ma60 {
                *state = false;
            }
        }
    }
}

fn contract_for(ctx: &BarOpenContext<'_>, product: &str) -> (Option<Symbol>, &'static str, bool) {
    match product {
        "IF" => (ctx.dominant_future(FutureProduct::If), "000300.SH", true),
        "IH" => (ctx.dominant_future(FutureProduct::Ih), "000016.SH", true),
        "IM" => (ctx.dominant_future(FutureProduct::Im), "000852.SH", false),
        "IC" => (ctx.dominant_future(FutureProduct::Ic), "000905.SH", false),
        _ => {
            if let Some(d) = ctx.dominant_future(FutureProduct::Im) {
                (Some(d), "000852.SH", false)
            } else {
                (ctx.dominant_future(FutureProduct::Ic), "000905.SH", false)
            }
        }
    }
}

fn contract_ann_basis(
    ctx: &BarOpenContext<'_>,
    dom: Symbol,
    idx_sym: &str,
    today: DateInt,
) -> Option<f64> {
    let info = ctx.future_info(dom)?;
    let fbar = ctx.future_bar(dom)?;
    let pre_s = fbar.pre_settle_opt().or_else(|| fbar.open_opt())?.to_f64();
    let idx_hist = ctx.index_history(Symbol::from_str(idx_sym), 5);
    let idx_close = idx_hist
        .iter()
        .rev()
        .find(|b| !b.close.is_none() && b.close.to_f64() > 0.0)?
        .close
        .to_f64();
    if idx_close <= 0.0 || pre_s <= 0.0 {
        return None;
    }
    let dte = days_between(today, info.delist_date).max(10) as f64;
    Some((pre_s / idx_close - 1.0) * (365.0 / dte))
}

fn estimate_portfolio_beta(
    ctx: &BarOpenContext<'_>,
    stock_targets: &BTreeMap<Symbol, i32>,
    beta_window: usize,
    index_symbol: &str,
) -> Option<f64> {
    let idx_sym = Symbol::from_str(index_symbol);
    let idx_hist = ctx.index_history(idx_sym, beta_window + 1);
    if idx_hist.len() < 20 {
        return None;
    }
    let mut w_sum = 0.0_f64;
    let mut b_sum = 0.0_f64;
    for (&sym, &wbps) in stock_targets {
        if wbps <= 0 {
            continue;
        }
        let hist = ctx.history(sym, beta_window + 1, AdjustMode::Forward);
        if let Some((sr, br)) = stats::aligned_returns(hist, idx_hist) {
            let win = sr.len().min(beta_window);
            if win >= 20 {
                if let Some(beta) = stats::rolling_beta(&sr, &br, win) {
                    if beta.is_finite() {
                        let clipped = beta.clamp(0.2, 2.5);
                        let w = wbps as f64;
                        w_sum += w;
                        b_sum += w * clipped;
                    }
                }
            }
        }
    }
    if w_sum > 0.0 {
        Some((b_sum / w_sum).clamp(0.4, 1.5))
    } else {
        None
    }
}

fn estimate_two_factor_betas(
    ctx: &BarOpenContext<'_>,
    stock_targets: &BTreeMap<Symbol, i32>,
    beta_window: usize,
    idx_if: &str,
    idx_sm: &str,
) -> Option<(f64, f64)> {
    let if_hist = ctx.index_history(Symbol::from_str(idx_if), beta_window + 1);
    let sm_hist = ctx.index_history(Symbol::from_str(idx_sm), beta_window + 1);
    if if_hist.len() < 21 || sm_hist.len() < 21 {
        return None;
    }

    let mut r_if: BTreeMap<DateInt, f64> = BTreeMap::new();
    for w in if_hist.windows(2) {
        let p0 = w[0].close.to_f64();
        let p1 = w[1].close.to_f64();
        if !w[0].close.is_none() && !w[1].close.is_none() && p0 > 0.0 && p1 > 0.0 {
            r_if.insert(w[1].trade_date, p1 / p0 - 1.0);
        }
    }
    let mut r_sm: BTreeMap<DateInt, f64> = BTreeMap::new();
    for w in sm_hist.windows(2) {
        let p0 = w[0].close.to_f64();
        let p1 = w[1].close.to_f64();
        if !w[0].close.is_none() && !w[1].close.is_none() && p0 > 0.0 && p1 > 0.0 {
            r_sm.insert(w[1].trade_date, p1 / p0 - 1.0);
        }
    }

    let common_dates: Vec<DateInt> = r_if
        .keys()
        .copied()
        .filter(|d| r_sm.contains_key(d))
        .collect();
    if common_dates.len() < 20 {
        return None;
    }

    let mut port_num: BTreeMap<DateInt, f64> = BTreeMap::new();
    let mut port_den: BTreeMap<DateInt, f64> = BTreeMap::new();
    for (&sym, &wbps) in stock_targets {
        if wbps <= 0 {
            continue;
        }
        let wf = wbps as f64;
        let hist = ctx.history(sym, beta_window + 1, AdjustMode::Forward);
        for w in hist.windows(2) {
            if w[0].close.is_none() || w[1].close.is_none() {
                continue;
            }
            let p0 = w[0].close.to_f64();
            let p1 = w[1].close.to_f64();
            if p0 > 0.0 && p1 > 0.0 {
                let d = w[1].trade_date;
                if r_if.contains_key(&d) && r_sm.contains_key(&d) {
                    let r = p1 / p0 - 1.0;
                    if r.is_finite() {
                        *port_num.entry(d).or_insert(0.0) += wf * r;
                        *port_den.entry(d).or_insert(0.0) += wf;
                    }
                }
            }
        }
    }

    let mut triples: Vec<(f64, f64, f64)> = Vec::with_capacity(common_dates.len());
    for d in common_dates {
        let den = port_den.get(&d).copied().unwrap_or(0.0);
        if den > 0.0 {
            let y = port_num.get(&d).copied().unwrap_or(0.0) / den;
            if let (Some(&x1), Some(&x2)) = (r_if.get(&d), r_sm.get(&d)) {
                if x1.is_finite() && x2.is_finite() && y.is_finite() {
                    triples.push((x1, x2, y));
                }
            }
        }
    }
    if triples.len() < 20 {
        return None;
    }

    let n = triples.len() as f64;
    let mx1 = triples.iter().map(|t| t.0).sum::<f64>() / n;
    let mx2 = triples.iter().map(|t| t.1).sum::<f64>() / n;
    let my = triples.iter().map(|t| t.2).sum::<f64>() / n;

    let mut s11 = 0.0_f64;
    let mut s22 = 0.0_f64;
    let mut s12 = 0.0_f64;
    let mut sy1 = 0.0_f64;
    let mut sy2 = 0.0_f64;
    for (x1, x2, y) in triples {
        let dx1 = x1 - mx1;
        let dx2 = x2 - mx2;
        let dy = y - my;
        s11 += dx1 * dx1;
        s22 += dx2 * dx2;
        s12 += dx1 * dx2;
        sy1 += dx1 * dy;
        sy2 += dx2 * dy;
    }

    let ridge = 0.05 * 0.5 * (s11 + s22);
    s11 += ridge;
    s22 += ridge;
    let det = s11 * s22 - s12 * s12;
    if det <= 1e-18 {
        return None;
    }

    let mut b1 = (s22 * sy1 - s12 * sy2) / det;
    let mut b2 = (s11 * sy2 - s12 * sy1) / det;
    if b1 < 0.0 {
        b1 = 0.0;
        b2 = if s22 > 0.0 { (sy2 / s22).clamp(0.0, 1.3) } else { 0.0 };
    } else if b2 < 0.0 {
        b2 = 0.0;
        b1 = if s11 > 0.0 { (sy1 / s11).clamp(0.0, 1.3) } else { 0.0 };
    }
    b1 = b1.clamp(0.0, 1.2);
    b2 = b2.clamp(0.0, 1.2);
    if b1 + b2 > 1.35 {
        let scale = 1.35 / (b1 + b2);
        b1 *= scale;
        b2 *= scale;
    }
    Some((b1, b2))
}

fn compute_dual_ma_r18(
    ctx: &BarOpenContext<'_>,
    max_bps: i32,
    idle_val_share_pct: i32,
) -> (i32, i32) {
    let bars = ctx.index_history(Symbol::from_str("000852.SH"), 60);
    let mut closes: Vec<i128> = Vec::with_capacity(bars.len());
    for b in bars {
        if !b.close.is_none() && b.close.raw() > 0 {
            closes.push(i128::from(b.close.raw()));
        }
    }
    let main_bps = if closes.len() >= 20 {
        let last_c = *closes.last().unwrap_or(&0);
        let sum20: i128 = closes[closes.len() - 20..].iter().copied().sum();
        let above20 = last_c.saturating_mul(20) >= sum20;
        let above60 = if closes.len() >= 60 {
            let sum60: i128 = closes[closes.len() - 60..].iter().copied().sum();
            last_c.saturating_mul(60) >= sum60
        } else {
            above20
        };
        let tier_pct: i32 = match (above20, above60) {
            (true, true) => 95,
            (true, false) => 75,
            (false, true) => 70,
            (false, false) => 25,
        };
        (tier_pct * 100).min(max_bps)
    } else {
        max_bps
    };
    let idle_bps = (max_bps - main_bps).max(0);
    let def_bps = (idle_bps * idle_val_share_pct) / 100;
    (main_bps, def_bps)
}

fn compute_vol_target_budget(
    ctx: &BarOpenContext<'_>,
    max_bps: i32,
    min_bps: i32,
    target_vol_pct: usize,
) -> i32 {
    let bars = ctx.index_history(Symbol::from_str("000852.SH"), 25);
    let closes: Vec<f64> = bars
        .iter()
        .filter_map(|b| (!b.close.is_none() && b.close.to_f64() > 0.0).then(|| b.close.to_f64()))
        .collect();
    if closes.len() < 15 {
        return max_bps;
    }
    let rets: Vec<f64> = closes.windows(2).map(|w| w[1] / w[0] - 1.0).collect();
    let n = rets.len() as f64;
    let mean = rets.iter().sum::<f64>() / n;
    let var = rets.iter().map(|r| (r - mean) * (r - mean)).sum::<f64>() / (n - 1.0).max(1.0);
    let rv_ann = (var * 252.0).sqrt();
    if !rv_ann.is_finite() || rv_ann <= 0.01 {
        return max_bps;
    }
    let scale = (target_vol_pct as f64 / 100.0) / rv_ann;
    let raw_bps = (scale * f64::from(max_bps)).round() as i32;
    raw_bps.clamp(min_bps.min(max_bps), max_bps)
}

fn apply_micro_cap_soft_limit(
    ctx: &BarOpenContext<'_>,
    weights: &mut BTreeMap<Symbol, i32>,
    micro_cap_yi: i64,
    micro_cap_max_pct: i32,
) {
    if micro_cap_max_pct >= 100 || micro_cap_yi <= 0 || weights.is_empty() {
        return;
    }
    let threshold_raw = Money::cny_yuan(micro_cap_yi.saturating_mul(ONE_YI)).raw();
    let mut small_syms: Vec<Symbol> = Vec::new();
    let mut large_syms: Vec<Symbol> = Vec::new();
    let mut small_sum: i64 = 0;
    let mut large_sum: i64 = 0;

    for (&sym, &w) in weights.iter() {
        if w <= 0 {
            continue;
        }
        let is_small = ctx
            .share_capital(sym)
            .and_then(|sc| sc.prev_circulating_market_cap_opt())
            .is_some_and(|mc| mc.raw() < threshold_raw);
        if is_small {
            small_syms.push(sym);
            small_sum += i64::from(w);
        } else {
            large_syms.push(sym);
            large_sum += i64::from(w);
        }
    }
    let total = small_sum + large_sum;
    if total <= 0 || large_sum <= 0 {
        return;
    }
    let cap_small = (total * i64::from(micro_cap_max_pct)) / 100;
    if small_sum <= cap_small {
        return;
    }
    let target_large = total - cap_small;
    for sym in small_syms {
        if let Some(w) = weights.get_mut(&sym) {
            *w = ((i64::from(*w) * cap_small) / small_sum) as i32;
        }
    }
    for sym in large_syms {
        if let Some(w) = weights.get_mut(&sym) {
            *w = ((i64::from(*w) * target_large) / large_sum) as i32;
        }
    }
    weights.retain(|_, w| *w > 0);
}

fn equal_allocate_bps(selected: &[Symbol], target_bps: i32) -> BTreeMap<Symbol, i32> {
    let mut weights = BTreeMap::new();
    let n = selected.len();
    if n == 0 || target_bps <= 0 {
        return weights;
    }
    let base = target_bps / (n as i32);
    let rem = target_bps - base * (n as i32);
    for (i, &sym) in selected.iter().enumerate() {
        let w = base + if (i as i32) < rem { 1 } else { 0 };
        if w > 0 {
            weights.insert(sym, w);
        }
    }
    weights
}

fn apply_score_tilt_and_cap(
    weights: &mut BTreeMap<Symbol, i32>,
    factor_rows: &[FactorView],
    max_weight_bps: i32,
) {
    if weights.is_empty() {
        return;
    }
    let mut val_map: BTreeMap<Symbol, f64> = BTreeMap::new();
    for f in factor_rows {
        if f.value.is_finite() {
            val_map.insert(f.symbol, f.value);
        }
    }
    let mut min_v = f64::INFINITY;
    let mut max_v = f64::NEG_INFINITY;
    for &sym in weights.keys() {
        if let Some(&v) = val_map.get(&sym) {
            if v < min_v {
                min_v = v;
            }
            if v > max_v {
                max_v = v;
            }
        }
    }
    if min_v.is_finite() && max_v.is_finite() && max_v - min_v > 1e-9 {
        let span = max_v - min_v;
        for (&sym, w) in weights.iter_mut() {
            if let Some(&v) = val_map.get(&sym) {
                let norm = ((v - min_v) / span).clamp(0.0, 1.0);
                let mult = 0.50 + 1.50 * norm;
                *w = ((*w as f64) * mult).round().max(1.0) as i32;
            }
        }
        rescale_to_bps(weights, 10_000);
    }

    if max_weight_bps > 0 && (max_weight_bps as i64) * (weights.len() as i64) >= 10_000 {
        for _ in 0..3 {
            let mut excess: i64 = 0;
            let mut uncapped_sum: i64 = 0;
            let mut any_capped = false;
            for w in weights.values_mut() {
                if *w > max_weight_bps {
                    excess += i64::from(*w - max_weight_bps);
                    *w = max_weight_bps;
                    any_capped = true;
                } else {
                    uncapped_sum += i64::from(*w);
                }
            }
            if !any_capped || excess <= 0 || uncapped_sum <= 0 {
                break;
            }
            for w in weights.values_mut() {
                if *w < max_weight_bps {
                    let add = ((excess * i64::from(*w)) / uncapped_sum) as i32;
                    *w = w.saturating_add(add);
                }
            }
        }
        rescale_to_bps(weights, 10_000);
    }
}

fn select_alpha_norm_slot(
    ctx: &BarOpenContext<'_>,
    ranked_filtered: &[Symbol],
    cons_vec: &[Symbol],
    match_index_sectors: bool,
    keep_cap_filter: bool,
    locked: &LockedPositions,
    allocator: &WeightAllocator,
    weight_mode: &str,
    factor_rows: &[FactorView],
    max_stock_weight_bps: i32,
    top_k: usize,
    hold_k: usize,
    max_sector_pct: usize,
    min_cap_yi: i64,
    min_amt_wan: i64,
) -> StrategyResult<BTreeMap<Symbol, i32>> {
    if !match_index_sectors || cons_vec.is_empty() {
        let filter = build_filter(min_cap_yi, min_amt_wan);
        let cfg = TopKBufferConfig::new(top_k, hold_k, max_sector_pct);
        let sel = select_topk_with_buffer(
            ctx,
            ranked_filtered,
            &locked.held,
            &locked.locked,
            &locked.locked_sector_counts,
            &filter,
            &cfg,
        )?;
        let mut slot_w = if weight_mode == "EQUAL" {
            equal_allocate_bps(&sel.selected, 10_000)
        } else {
            allocator.allocate_bps(ctx, &sel.selected, 10_000)?
        };
        if weight_mode == "SCORE_INV_VOL" {
            apply_score_tilt_and_cap(&mut slot_w, factor_rows, max_stock_weight_bps);
        }
        return Ok(slot_w);
    }

    // Exact circulating-cap sector weighting over active index constituents.
    let mut sec_cap: BTreeMap<String, f64> = BTreeMap::new();
    let mut tot_cap = 0.0_f64;
    for &sym in cons_vec {
        let sec = ctx
            .industry(sym)
            .map(|iv| iv.sector_str().to_owned())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "OTHER".into());
        let cap = ctx
            .share_capital(sym)
            .and_then(|sc| sc.prev_circulating_market_cap_opt())
            .map(|m| m.to_f64().max(0.0))
            .unwrap_or(1.0);
        *sec_cap.entry(sec).or_insert(0.0) += cap;
        tot_cap += cap;
    }
    if tot_cap <= 0.0 || sec_cap.is_empty() {
        let filter = build_filter(0, min_amt_wan);
        let cfg = TopKBufferConfig::new(top_k, hold_k, max_sector_pct);
        let sel = select_topk_with_buffer(
            ctx,
            ranked_filtered,
            &locked.held,
            &locked.locked,
            &locked.locked_sector_counts,
            &filter,
            &cfg,
        )?;
        return allocator.allocate_bps(ctx, &sel.selected, 10_000);
    }

    let mut ranked_by_sec: BTreeMap<String, Vec<Symbol>> = BTreeMap::new();
    for &sym in ranked_filtered {
        let sec = ctx
            .industry(sym)
            .map(|iv| iv.sector_str().to_owned())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "OTHER".into());
        ranked_by_sec.entry(sec).or_default().push(sym);
    }

    // Enforce cap floor when matching sectors on ALL-stock universe; skip inside official index constituents.
    let sec_filter = build_filter(if keep_cap_filter { min_cap_yi } else { 0 }, min_amt_wan);
    let empty_sec: BTreeMap<String, usize> = BTreeMap::new();
    let mut slot_w: BTreeMap<Symbol, i32> = BTreeMap::new();

    for (sec, cap) in sec_cap {
        let Some(sec_ranked) = ranked_by_sec.get(&sec) else {
            continue;
        };
        if sec_ranked.is_empty() {
            continue;
        }
        let w_sec = cap / tot_cap;
        let sec_bps = (w_sec * 10_000.0).round() as i32;
        if sec_bps <= 0 {
            continue;
        }
        let k_sec = ((top_k as f64) * w_sec).round().max(1.0) as usize;
        let hold_sec = ((hold_k as f64) * w_sec).round().max((k_sec + 1) as f64) as usize;
        let cfg = TopKBufferConfig::new(k_sec, hold_sec, 100);
        let sel = select_topk_with_buffer(
            ctx,
            sec_ranked,
            &locked.held,
            &locked.locked,
            &empty_sec,
            &sec_filter,
            &cfg,
        )?;
        if !sel.selected.is_empty() {
            let sw = allocator.allocate_bps(ctx, &sel.selected, sec_bps)?;
            for (sym, w) in sw {
                if w > 0 {
                    *slot_w.entry(sym).or_insert(0) += w;
                }
            }
        }
    }

    rescale_to_bps(&mut slot_w, 10_000);
    Ok(slot_w)
}

fn execute_short_leg(
    ctx: &mut BarOpenContext<'_>,
    dom: Symbol,
    idx_sym: &str,
    short_target_notional: f64,
    merged_stocks: &BTreeMap<Symbol, i32>,
    beta_window: usize,
    use_beta_scaling: bool,
    hedge_deadband_pct: usize,
    short_rolled: bool,
    max_margin_avail: f64,
    sum_beta: &mut f64,
    beta_days: &mut usize,
) -> (f64, f64) {
    let (Some(info), Some(fbar)) = (ctx.future_info(dom), ctx.future_bar(dom)) else {
        return (0.0, 0.0);
    };
    let Some(px) = fbar.open_opt().or_else(|| fbar.pre_settle_opt()) else {
        return (0.0, 0.0);
    };
    let c_notional = px.to_f64() * f64::from(info.multiplier);
    if c_notional <= 0.0 || max_margin_avail <= 0.0 {
        return (0.0, 0.0);
    }
    let port_beta = if use_beta_scaling {
        match estimate_portfolio_beta(ctx, merged_stocks, beta_window, idx_sym) {
            Some(b) => {
                *sum_beta += b;
                *beta_days += 1;
                b
            }
            None => 1.0,
        }
    } else {
        1.0
    };
    let raw_lots = ((short_target_notional * port_beta) / c_notional).round() as i64;
    let max_safe = (max_margin_avail / (c_notional * FUT_MARGIN_RATE)).floor() as i64;
    let target_lots = raw_lots.clamp(0, max_safe.max(0));
    let cur_lots = ctx
        .future_position(1, dom, PositionSide::Short)
        .map_or(0, |p| p.total_qty.to_whole_shares().unwrap_or(0));
    let db = ((target_lots.unsigned_abs() as usize * hedge_deadband_pct + 50) / 100).max(1) as i64;
    let eff_lots = if target_lots > 0
        && (short_rolled || cur_lots == 0 || (target_lots - cur_lots).abs() >= db)
    {
        let _ = ctx.order_future_target_lots(1, dom, PositionSide::Short, target_lots, OrderType::Market);
        target_lots
    } else if target_lots == 0 && cur_lots > 0 {
        let _ = ctx.order_future_target_lots(1, dom, PositionSide::Short, 0, OrderType::Market);
        0
    } else {
        cur_lots
    };
    let notional = (eff_lots as f64) * c_notional;
    (notional, notional * FUT_MARGIN_RATE)
}

impl Strategy for MfPureAlphaHedged {
    type Params = Params;

    fn metadata(&self) -> StrategyMeta {
        StrategyMeta {
            name: "mf_pure_alpha_hedged".into(),
            version: "2.4.0".into(),
            description: "纯股票多因子Alpha(SCORE_INV_VOL/EQUAL/INV_VOL加权+全市场独立行业配平+平滑2因子MinVar/Trend-MinVar对冲+可控保证金上限与费用缓冲) + GRU排雷 + 股指期货对冲（ABI v5，零债券零黄金）".into(),
        }
    }

    fn init(&mut self, _ctx: &mut InitContext<'_>, params: Self::Params) -> StrategyResult<()> {
        if params.alpha_hold_k < params.alpha_top_k || params.def_hold_k < params.def_top_k {
            return Err("hold_k must be >= top_k for both sleeves".into());
        }
        if params.fut_min_share_bps > params.fut_target_share_bps
            || params.fut_target_share_bps > params.fut_max_share_bps
        {
            return Err("require fut_min_share_bps <= fut_target_share_bps <= fut_max_share_bps".into());
        }
        self.alpha_book = Some(StaggeredWeightBook::with_warmup_mode(
            params.tranches,
            TrancheWarmupMode::Immediate,
        ));
        self.alpha_b_book = Some(StaggeredWeightBook::with_warmup_mode(
            params.tranches,
            TrancheWarmupMode::Immediate,
        ));
        self.def_book = Some(StaggeredWeightBook::with_warmup_mode(
            params.tranches,
            TrancheWarmupMode::Immediate,
        ));
        self.params = params;
        Ok(())
    }

    fn on_bar_open(&mut self, ctx: &mut BarOpenContext<'_>) -> StrategyResult<()> {
        let has_alpha = !ctx.factors("alpha").is_empty();
        let has_def = !ctx.factors("defensive").is_empty();
        let has_alpha_b = !ctx.factors("alpha_b").is_empty();
        let has_veto = !ctx.factors("veto").is_empty();
        if !has_alpha && !has_def {
            return Ok(());
        }

        let has_fut_sub = self.params.hedge_mode != "NONE"
            && ctx.subportfolios().len() >= 2
            && ctx.subportfolios()[1].kind == SubPortfolioKind::IndexFutures;

        // 1. SubPortfolio cash balancing.
        let mut fut_needs_cash = false;
        if has_fut_sub {
            let total_eq = ctx.account().total_equity;
            let stock_sub = ctx.subportfolios()[0];
            let fut_sub = ctx.subportfolios()[1];
            let min_transfer = money_yuan_to_money(MIN_TRANSFER_YUAN, total_eq);
            let target_fut_eq = cny_mul_bps(total_eq, self.params.fut_target_share_bps);
            let min_fut_eq = cny_mul_bps(total_eq, self.params.fut_min_share_bps);
            let max_fut_eq = cny_mul_bps(total_eq, self.params.fut_max_share_bps);

            if !fut_sub.total_equity.is_none() && fut_sub.total_equity.raw() < min_fut_eq.raw() {
                fut_needs_cash = true;
                let need_raw = target_fut_eq.raw().saturating_sub(fut_sub.total_equity.raw());
                let stock_avail_raw = if stock_sub.available_cash.is_none() {
                    0
                } else {
                    (stock_sub.available_cash.raw() as i128 * 80 / 100) as i64
                };
                let amt_raw = need_raw.min(stock_avail_raw).max(0);
                if amt_raw >= min_transfer.raw() {
                    let amt = Money::from_raw(amt_raw, total_eq.currency, total_eq.scale);
                    if ctx.transfer_cash(0, 1, amt).is_ok() {
                        self.transfers_to_fut += 1;
                    }
                }
            } else if !fut_sub.total_equity.is_none()
                && fut_sub.total_equity.raw() > max_fut_eq.raw()
            {
                let excess_raw = fut_sub.total_equity.raw().saturating_sub(target_fut_eq.raw());
                let margin_used = if fut_sub.margin_used.is_none() {
                    0
                } else {
                    fut_sub.margin_used.raw()
                };
                let fut_avail = if fut_sub.available_cash.is_none() {
                    0
                } else {
                    fut_sub.available_cash.raw()
                };
                let min_free_cash = (margin_used as i128 * 50 / 100) as i64;
                let transferable_raw = excess_raw.min(fut_avail.saturating_sub(min_free_cash)).max(0);
                if transferable_raw >= min_transfer.raw() {
                    let amt = Money::from_raw(transferable_raw, total_eq.currency, total_eq.scale);
                    if ctx.transfer_cash(1, 0, amt).is_ok() {
                        self.transfers_to_stock += 1;
                    }
                }
            }
        }

        // 2. Pure-Stock SubPortfolio 0 (ALL books ALWAYS pushed normalized at 10,000 bps!).
        let total_eq = ctx.account().total_equity;
        let stock_budget_bps = if has_fut_sub && fut_needs_cash {
            self.params.max_stock_util_bps.saturating_sub(500).max(0)
        } else {
            self.params.max_stock_util_bps
        };
        let locked = LockedPositions::scan(ctx, Some(SecurityType::Stock))?;
        let locked_sub_bps = if has_fut_sub {
            let sub_share_bps = money_to_bps(ctx.subportfolios()[0].total_equity, total_eq).max(1);
            ((i64::from(locked.locked_bps) * BPS_DENOM_I128 as i64) / i64::from(sub_share_bps))
                .clamp(0, i64::from(stock_budget_bps)) as i32
        } else {
            locked.locked_bps.clamp(0, stock_budget_bps)
        };

        let (mut req_alpha, mut req_def) = match self.params.alloc_mode.as_str() {
            "FIXED" => (self.params.alpha_weight_bps.max(0), self.params.def_weight_bps.max(0)),
            "VOL_TARGET" => {
                let b = compute_vol_target_budget(
                    ctx,
                    stock_budget_bps,
                    self.params.min_vol_util_bps,
                    self.params.target_vol_pct,
                );
                (b, 0)
            }
            _ => compute_dual_ma_r18(ctx, stock_budget_bps, self.params.idle_val_share_pct),
        };
        if self.params.budget_smooth_days > 1 {
            self.alpha_bps_hist.push_back(req_alpha);
            while self.alpha_bps_hist.len() > self.params.budget_smooth_days {
                self.alpha_bps_hist.pop_front();
            }
            self.def_bps_hist.push_back(req_def);
            while self.def_bps_hist.len() > self.params.budget_smooth_days {
                self.def_bps_hist.pop_front();
            }
            let n_a = self.alpha_bps_hist.len() as i64;
            let n_d = self.def_bps_hist.len() as i64;
            req_alpha = (self.alpha_bps_hist.iter().map(|&x| i64::from(x)).sum::<i64>() / n_a) as i32;
            req_def = (self.def_bps_hist.iter().map(|&x| i64::from(x)).sum::<i64>() / n_d) as i32;
        }
        let eq_avail_bps = (stock_budget_bps - locked_sub_bps).max(0);
        let req_sum = req_alpha.saturating_add(req_def);
        let (alpha_bps, def_bps) = if req_sum <= eq_avail_bps || req_sum == 0 {
            (req_alpha, req_def)
        } else {
            let a = ((i64::from(req_alpha) * i64::from(eq_avail_bps)) / i64::from(req_sum)) as i32;
            let d = (eq_avail_bps - a).max(0);
            (a, d)
        };

        let use_b = has_alpha_b && self.params.alpha_b_weight_pct > 0;
        let b_bps = if use_b {
            ((i64::from(alpha_bps) * i64::from(self.params.alpha_b_weight_pct)) / 100) as i32
        } else {
            0
        };
        let a_bps = (alpha_bps - b_bps).max(0);

        let veto_set = if has_veto && self.params.veto_bottom_pct > 0 {
            compute_veto_set(ctx.factors("veto"), self.params.veto_bottom_pct)
        } else {
            BTreeSet::new()
        };

        let cons_vec: Vec<Symbol> = if self.params.universe_index != "ALL" {
            ctx.index_constituents(Symbol::from_str(&self.params.universe_index))
                .to_vec()
        } else {
            Vec::new()
        };
        let cons_set: BTreeSet<Symbol> = cons_vec.iter().copied().collect();
        let sec_cons_vec: Vec<Symbol> = if self.params.sector_match_index != "NONE" {
            ctx.index_constituents(Symbol::from_str(&self.params.sector_match_index))
                .to_vec()
        } else if self.params.match_index_sectors && !cons_vec.is_empty() {
            cons_vec.clone()
        } else {
            Vec::new()
        };
        let do_sec_match = !sec_cons_vec.is_empty();
        let keep_cap_filter = self.params.universe_index == "ALL";

        let allocator = WeightAllocator::InvVol(InvVolConfig::default());

        // Always update alpha_book normalized to 10,000 bps.
        if has_alpha {
            let ranked_raw = ranked_factor_symbols(ctx.factors("alpha"));
            let mut filtered: Vec<Symbol> = Vec::with_capacity(ranked_raw.len());
            for (idx, s) in ranked_raw.into_iter().enumerate() {
                if !cons_set.is_empty() && !cons_set.contains(&s) {
                    continue;
                }
                if !veto_set.is_empty() && veto_set.contains(&s) && !locked.held.contains(&s) {
                    if idx < self.params.alpha_top_k * 2 {
                        self.veto_blocked_sum += 1;
                    }
                    continue;
                }
                filtered.push(s);
            }
            let slot_w = select_alpha_norm_slot(
                ctx,
                &filtered,
                &sec_cons_vec,
                do_sec_match,
                keep_cap_filter,
                &locked,
                &allocator,
                self.params.weight_mode.as_str(),
                ctx.factors("alpha"),
                self.params.max_stock_weight_bps,
                self.params.alpha_top_k,
                self.params.alpha_hold_k,
                self.params.alpha_max_sector_pct,
                self.params.alpha_min_cap_yi,
                self.params.alpha_min_amt_wan,
            )?;
            self.alpha_book.as_mut().unwrap().push_tranche(slot_w)?;
        }

        // Always update alpha_b_book normalized to 10,000 bps when enabled.
        if use_b {
            let ranked_raw = ranked_factor_symbols(ctx.factors("alpha_b"));
            let filtered: Vec<Symbol> = ranked_raw
                .into_iter()
                .filter(|s| {
                    (cons_set.is_empty() || cons_set.contains(s))
                        && (veto_set.is_empty() || !veto_set.contains(s) || locked.held.contains(s))
                })
                .collect();
            let slot_w = select_alpha_norm_slot(
                ctx,
                &filtered,
                &sec_cons_vec,
                do_sec_match,
                keep_cap_filter,
                &locked,
                &allocator,
                self.params.weight_mode.as_str(),
                ctx.factors("alpha_b"),
                self.params.max_stock_weight_bps,
                self.params.alpha_top_k,
                self.params.alpha_hold_k,
                self.params.alpha_max_sector_pct,
                self.params.alpha_min_cap_yi,
                self.params.alpha_min_amt_wan,
            )?;
            self.alpha_b_book.as_mut().unwrap().push_tranche(slot_w)?;
        }

        // Always update def_book normalized to 10,000 bps (prevents stale bear tranches!).
        if has_def {
            let ranked = ranked_factor_symbols(ctx.factors("defensive"));
            let filter = build_filter(self.params.def_min_cap_yi, self.params.def_min_amt_wan);
            let sel_cfg = TopKBufferConfig::new(
                self.params.def_top_k,
                self.params.def_hold_k,
                self.params.def_max_sector_pct,
            );
            let sel = select_topk_with_buffer(
                ctx,
                &ranked,
                &locked.held,
                &locked.locked,
                &locked.locked_sector_counts,
                &filter,
                &sel_cfg,
            )?;
            let slot_w = allocator.allocate_bps(ctx, &sel.selected, 10_000)?;
            self.def_book.as_mut().unwrap().push_tranche(slot_w)?;
        }

        // Scale each normalized book by TODAY's exact target budget.
        let mut alpha_targets: BTreeMap<Symbol, i32> = BTreeMap::new();
        if a_bps > 0 && has_alpha {
            for (sym, w_norm) in self.alpha_book.as_ref().unwrap().target_weights_bps() {
                let w = ((i64::from(w_norm) * i64::from(a_bps)) / 10_000) as i32;
                if w > 0 {
                    *alpha_targets.entry(sym).or_insert(0) += w;
                }
            }
        }
        if b_bps > 0 && use_b {
            for (sym, w_norm) in self.alpha_b_book.as_ref().unwrap().target_weights_bps() {
                let w = ((i64::from(w_norm) * i64::from(b_bps)) / 10_000) as i32;
                if w > 0 {
                    *alpha_targets.entry(sym).or_insert(0) += w;
                }
            }
        }

        let mut def_targets: BTreeMap<Symbol, i32> = BTreeMap::new();
        if def_bps > 0 && has_def {
            for (sym, w_norm) in self.def_book.as_ref().unwrap().target_weights_bps() {
                let w = ((i64::from(w_norm) * i64::from(def_bps)) / 10_000) as i32;
                if w > 0 {
                    *def_targets.entry(sym).or_insert(0) += w;
                }
            }
        }

        let alpha_sum_bps: i32 = alpha_targets.values().copied().sum();
        let def_sum_bps: i32 = def_targets.values().copied().sum();

        let mut merged_stocks: BTreeMap<Symbol, i32> = BTreeMap::new();
        for (&sym, &w) in &alpha_targets {
            *merged_stocks.entry(sym).or_insert(0) += w;
        }
        for (&sym, &w) in &def_targets {
            *merged_stocks.entry(sym).or_insert(0) += w;
        }

        apply_micro_cap_soft_limit(
            ctx,
            &mut merged_stocks,
            self.params.micro_cap_yi,
            self.params.micro_cap_max_pct,
        );

        for sym in &locked.locked {
            merged_stocks.remove(sym);
        }
        let stock_sum: i32 = merged_stocks.values().copied().sum();
        let max_stock_sum = (stock_budget_bps - locked_sub_bps).max(0);
        if stock_sum > max_stock_sum && stock_sum > 0 {
            for w in merged_stocks.values_mut() {
                *w = ((i64::from(*w) * i64::from(max_stock_sum)) / i64::from(stock_sum)) as i32;
            }
        }

        let executor = ThreePassExecutor::new()
            .with_stock_deadband(Deadband::RelativePctMinBps {
                pct: self.params.deadband_pct as u16,
                min_bps: self.params.min_deadband_bps,
            })
            .with_skip_deadband_on_entry(true)
            .with_max_total_weight_bps(stock_budget_bps)
            .with_cost_buffer_bps(self.params.cost_buffer_bps);
        executor.execute(ctx, &merged_stocks)?;

        let total_eq_f64 = total_eq.to_f64();
        let stock_sub_eq_f64 = if has_fut_sub {
            ctx.subportfolios()[0].total_equity.to_f64()
        } else {
            total_eq_f64
        };
        let sub_share_f64 = if has_fut_sub {
            stock_sub_eq_f64 / total_eq_f64.max(1.0)
        } else {
            1.0
        };

        // 3. CFFEX Equity Index Futures Sleeve ONLY (IF / IH / IC / IM).
        let mut actual_short_if_notional = 0.0_f64;
        let mut actual_short_icim_notional = 0.0_f64;
        let mut actual_long_notional = 0.0_f64;
        let mut eq_short_margin = 0.0_f64;
        let mut eq_long_margin = 0.0_f64;

        if has_fut_sub {
            let fut_max_margin_use = (self.params.fut_max_margin_pct as f64) / 100.0;
            let today = ctx.current_date();
            let fut_eq_f64 = ctx.subportfolios()[1].total_equity.to_f64();
            let mode = self.params.hedge_mode.as_str();

            update_ma60_regime(ctx, "000300.SH", &mut self.in_bear_300);
            update_ma60_regime(ctx, "000852.SH", &mut self.in_bear_852);
            if self.in_bear_300 {
                self.bear_300_days += 1;
            }
            if self.in_bear_852 {
                self.bear_852_days += 1;
            }
            if self.in_bear_300 && self.in_bear_852 {
                self.both_bear_days += 1;
            }

            let (imoric_dom, imoric_idx, _) = contract_for(ctx, "IM_OR_IC");
            let imoric_basis = imoric_dom.and_then(|d| contract_ann_basis(ctx, d, imoric_idx, today));
            if let Some(b) = imoric_basis {
                let sw_enter = -(self.params.basis_switch_pct as f64 / 100.0);
                let sw_exit = -((self.params.basis_switch_pct.saturating_sub(1)) as f64 / 100.0);
                if b < sw_enter {
                    self.use_if_short = true;
                } else if b > sw_exit {
                    self.use_if_short = false;
                }
                let l_enter = -(self.params.long_basis_enter_pct as f64 / 100.0);
                let l_exit = -(self.params.long_basis_exit_pct as f64 / 100.0);
                if b <= l_enter {
                    self.in_long_basis = true;
                } else if b >= l_exit {
                    self.in_long_basis = false;
                }
            }

            let stock_notional = stock_sub_eq_f64
                * (f64::from(alpha_sum_bps.saturating_add(def_sum_bps)) / 10_000.0);

            if mode == "DUAL_IF_IC_STATIC"
                || mode == "MINVAR_IF_IC"
                || mode == "MINVAR_IF_IMIC"
                || mode == "TREND_MINVAR_IC"
                || mode == "TREND_MINVAR_IMIC"
            {
                let if_dom = ctx.dominant_future(FutureProduct::If);
                let (sm_dom, sm_idx) = if mode == "MINVAR_IF_IMIC" || mode == "TREND_MINVAR_IMIC" {
                    let (d, idx, _) = contract_for(ctx, "IM_OR_IC");
                    (d, idx)
                } else {
                    (ctx.dominant_future(FutureProduct::Ic), "000905.SH")
                };
                let mut close_shorts: Vec<Symbol> = Vec::new();
                let mut close_longs: Vec<Symbol> = Vec::new();
                for p in ctx.future_positions(1) {
                    if !p.total_qty.is_positive() {
                        continue;
                    }
                    let expiring = ctx.future_info(p.symbol).is_some_and(|i| today >= i.delist_date);
                    if p.side == PositionSide::Short {
                        if expiring || (Some(p.symbol) != if_dom && Some(p.symbol) != sm_dom) {
                            close_shorts.push(p.symbol);
                        }
                    } else {
                        close_longs.push(p.symbol);
                    }
                }
                let mut rolled = false;
                for sym in close_shorts {
                    let _ = ctx.order_future_target_lots(1, sym, PositionSide::Short, 0, OrderType::Market);
                    rolled = true;
                    self.rolls += 1;
                }
                for sym in close_longs {
                    let _ = ctx.order_future_target_lots(1, sym, PositionSide::Long, 0, OrderType::Market);
                    self.rolls += 1;
                }

                let total_margin_cap = (fut_eq_f64 * fut_max_margin_use).max(0.0);
                let eff_ratio_bps = if mode == "TREND_MINVAR_IC" || mode == "TREND_MINVAR_IMIC" {
                    let raw_r = if self.in_bear_852 {
                        self.params.hedge_ratio_bps
                    } else {
                        self.params.bull_hedge_bps
                    };
                    if self.params.budget_smooth_days > 1 {
                        self.hedge_ratio_hist.push_back(raw_r);
                        while self.hedge_ratio_hist.len() > self.params.budget_smooth_days {
                            self.hedge_ratio_hist.pop_front();
                        }
                        let n_h = self.hedge_ratio_hist.len() as i64;
                        (self.hedge_ratio_hist.iter().map(|&x| i64::from(x)).sum::<i64>() / n_h) as i32
                    } else {
                        raw_r
                    }
                } else {
                    self.params.hedge_ratio_bps
                };
                let ratio_f = f64::from(eff_ratio_bps) / 10_000.0;
                let (if_mult, sm_mult, do_beta_scale) = if mode == "DUAL_IF_IC_STATIC" {
                    let iff = (self.params.if_share_pct.clamp(0, 100) as f64) / 100.0;
                    (iff, 1.0 - iff, self.params.use_beta_scaling)
                } else {
                    let (raw_if, raw_sm) = estimate_two_factor_betas(
                        ctx,
                        &merged_stocks,
                        self.params.beta_window,
                        "000300.SH",
                        sm_idx,
                    )
                    .unwrap_or((0.50, 0.45));
                    self.b_if_hist.push_back(raw_if);
                    while self.b_if_hist.len() > 5 {
                        self.b_if_hist.pop_front();
                    }
                    self.b_sm_hist.push_back(raw_sm);
                    while self.b_sm_hist.len() > 5 {
                        self.b_sm_hist.pop_front();
                    }
                    let mut b_if = self.b_if_hist.iter().sum::<f64>() / (self.b_if_hist.len() as f64);
                    let mut b_sm = self.b_sm_hist.iter().sum::<f64>() / (self.b_sm_hist.len() as f64);
                    if self.params.minvar_sm_cap_pct < 100 {
                        let sm_basis = sm_dom.and_then(|d| contract_ann_basis(ctx, d, sm_idx, today));
                        let sw_enter = -(self.params.basis_switch_pct as f64 / 100.0);
                        if sm_basis.is_some_and(|b| b < sw_enter) {
                            let tot = b_if + b_sm;
                            let max_sm = tot * (self.params.minvar_sm_cap_pct as f64 / 100.0);
                            if b_sm > max_sm {
                                b_if += b_sm - max_sm;
                                b_sm = max_sm;
                            }
                        }
                    }
                    self.sum_b_if += b_if;
                    self.sum_b_sm += b_sm;
                    self.minvar_days += 1;
                    (b_if, b_sm, false)
                };
                let mut used_margin = 0.0_f64;

                if let Some(dom) = if_dom {
                    if !merged_stocks.is_empty() {
                        let (n, m) = execute_short_leg(
                            ctx,
                            dom,
                            "000300.SH",
                            stock_notional * ratio_f * if_mult,
                            &merged_stocks,
                            self.params.beta_window,
                            do_beta_scale,
                            self.params.hedge_deadband_pct,
                            rolled,
                            (total_margin_cap - used_margin).max(0.0),
                            &mut self.sum_beta,
                            &mut self.beta_days,
                        );
                        actual_short_if_notional = n;
                        used_margin += m;
                        if n > 0.0 {
                            self.if_days += 1;
                        }
                    }
                }
                if let Some(dom) = sm_dom {
                    if !merged_stocks.is_empty() {
                        let (n, m) = execute_short_leg(
                            ctx,
                            dom,
                            sm_idx,
                            stock_notional * ratio_f * sm_mult,
                            &merged_stocks,
                            self.params.beta_window,
                            do_beta_scale,
                            self.params.hedge_deadband_pct,
                            rolled,
                            (total_margin_cap - used_margin).max(0.0),
                            &mut self.sum_beta,
                            &mut self.beta_days,
                        );
                        actual_short_icim_notional = n;
                        used_margin += m;
                        if n > 0.0 {
                            self.icim_days += 1;
                        }
                    }
                }
                eq_short_margin = used_margin;
            } else {
                let (eff_short_bps, want_short_if, want_long_bps): (i32, bool, i32) = match mode {
                    "STATIC" => {
                        let is_large = self.params.hedge_product == "IF" || self.params.hedge_product == "IH";
                        (self.params.hedge_ratio_bps, is_large, 0)
                    }
                    "CHEAP_BASIS_STATIC" => (self.params.hedge_ratio_bps, self.use_if_short, 0),
                    "TREND_SMART_HEDGE" => {
                        let r = if self.in_bear_852 {
                            self.params.hedge_ratio_bps
                        } else {
                            self.params.bull_hedge_bps
                        };
                        (r, self.use_if_short, 0)
                    }
                    "DUAL_BASIS_OVERLAY" => {
                        if self.in_bear_852 {
                            (self.params.hedge_ratio_bps, self.use_if_short, 0)
                        } else if self.in_long_basis {
                            (0, false, self.params.long_fut_bps)
                        } else {
                            (0, false, 0)
                        }
                    }
                    "OWN_INDEX_MA60" => {
                        if self.params.hedge_product == "IF" {
                            let r = if self.in_bear_300 { self.params.hedge_ratio_bps } else { 0 };
                            (r, true, 0)
                        } else {
                            let r = if self.in_bear_300 && self.in_bear_852 {
                                self.params.hedge_ratio_bps
                            } else {
                                0
                            };
                            (r, false, 0)
                        }
                    }
                    _ => (0, false, 0),
                };

                let (active_short_dom, active_short_idx, short_is_if_ih) = if eff_short_bps > 0 {
                    if mode == "STATIC" || mode == "OWN_INDEX_MA60" {
                        contract_for(ctx, self.params.hedge_product.as_str())
                    } else if want_short_if {
                        contract_for(ctx, "IF")
                    } else {
                        (imoric_dom, imoric_idx, false)
                    }
                } else {
                    (None, "000300.SH", false)
                };
                let active_long_dom = if want_long_bps > 0 { imoric_dom } else { None };

                let mut close_shorts: Vec<Symbol> = Vec::new();
                let mut close_longs: Vec<Symbol> = Vec::new();
                for p in ctx.future_positions(1) {
                    if !p.total_qty.is_positive() {
                        continue;
                    }
                    let expiring = ctx.future_info(p.symbol).is_some_and(|i| today >= i.delist_date);
                    if p.side == PositionSide::Short {
                        if expiring || active_short_dom != Some(p.symbol) {
                            close_shorts.push(p.symbol);
                        }
                    } else if expiring || active_long_dom != Some(p.symbol) {
                        close_longs.push(p.symbol);
                    }
                }
                let mut short_rolled = false;
                for sym in close_shorts {
                    let _ = ctx.order_future_target_lots(1, sym, PositionSide::Short, 0, OrderType::Market);
                    short_rolled = true;
                    self.rolls += 1;
                }
                let mut long_rolled = false;
                for sym in close_longs {
                    let _ = ctx.order_future_target_lots(1, sym, PositionSide::Long, 0, OrderType::Market);
                    long_rolled = true;
                    self.rolls += 1;
                }

                if let Some(dom) = active_short_dom {
                    if !merged_stocks.is_empty() {
                        let (n, m) = execute_short_leg(
                            ctx,
                            dom,
                            active_short_idx,
                            stock_notional * (f64::from(eff_short_bps) / 10_000.0),
                            &merged_stocks,
                            self.params.beta_window,
                            self.params.use_beta_scaling,
                            self.params.hedge_deadband_pct,
                            short_rolled,
                            (fut_eq_f64 * fut_max_margin_use).max(0.0),
                            &mut self.sum_beta,
                            &mut self.beta_days,
                        );
                        eq_short_margin = m;
                        if short_is_if_ih {
                            actual_short_if_notional = n;
                            if n > 0.0 {
                                self.if_days += 1;
                            }
                        } else {
                            actual_short_icim_notional = n;
                            if n > 0.0 {
                                self.icim_days += 1;
                            }
                        }
                    }
                }

                if let Some(dom) = active_long_dom {
                    if let (Some(info), Some(fbar)) = (ctx.future_info(dom), ctx.future_bar(dom)) {
                        if let Some(px) = fbar.open_opt().or_else(|| fbar.pre_settle_opt()) {
                            let c_notional = px.to_f64() * f64::from(info.multiplier);
                            if c_notional > 0.0 && fut_eq_f64 > 0.0 && total_eq_f64 > 0.0 {
                                let target_long =
                                    total_eq_f64 * (f64::from(want_long_bps) / 10_000.0);
                                let raw_lots = (target_long / c_notional).round() as i64;
                                let rem_margin =
                                    (fut_eq_f64 * fut_max_margin_use - eq_short_margin).max(0.0);
                                let max_safe =
                                    (rem_margin / (c_notional * FUT_MARGIN_RATE)).floor() as i64;
                                let target_lots = raw_lots.clamp(0, max_safe.max(0));
                                let cur_lots = ctx
                                    .future_position(1, dom, PositionSide::Long)
                                    .map_or(0, |p| p.total_qty.to_whole_shares().unwrap_or(0));
                                let db = ((target_lots.unsigned_abs() as usize
                                    * self.params.hedge_deadband_pct
                                    + 50)
                                    / 100)
                                    .max(1) as i64;
                                let eff_lots = if target_lots > 0
                                    && (long_rolled || cur_lots == 0 || (target_lots - cur_lots).abs() >= db)
                                {
                                    let _ = ctx.order_future_target_lots(
                                        1,
                                        dom,
                                        PositionSide::Long,
                                        target_lots,
                                        OrderType::Market,
                                    );
                                    target_lots
                                } else {
                                    cur_lots
                                };
                                actual_long_notional = (eff_lots as f64) * c_notional;
                                eq_long_margin = actual_long_notional * FUT_MARGIN_RATE;
                                if eff_lots > 0 {
                                    self.long_fut_days += 1;
                                }
                            }
                        }
                    }
                }
            }

            if fut_eq_f64 > 0.0 {
                let comb_margin = (eq_short_margin + eq_long_margin) / fut_eq_f64;
                self.sum_fut_margin_ratio += comb_margin;
                if comb_margin > self.max_fut_margin_ratio {
                    self.max_fut_margin_ratio = comb_margin;
                }
                self.fut_margin_days += 1;
            }
        }

        let denom = total_eq_f64.max(1.0);
        self.sum_alpha_tot_pct += sub_share_f64 * (f64::from(alpha_sum_bps) / 100.0);
        self.sum_def_tot_pct += sub_share_f64 * (f64::from(def_sum_bps) / 100.0);
        self.sum_short_if_pct += (actual_short_if_notional / denom) * 100.0;
        self.sum_short_icim_pct += (actual_short_icim_notional / denom) * 100.0;
        self.sum_long_fut_pct += (actual_long_notional / denom) * 100.0;
        self.sum_held_stocks += (merged_stocks.len() + locked.locked.len()) as f64;
        self.rebal_days += 1;
        Ok(())
    }

    fn on_finish(&mut self, ctx: &mut FinishContext<'_>) -> StrategyResult<()> {
        let d = (self.rebal_days.max(1)) as f64;
        let avg_beta = if self.beta_days > 0 {
            self.sum_beta / (self.beta_days as f64)
        } else {
            1.0
        };
        let avg_fut_margin = if self.fut_margin_days > 0 {
            self.sum_fut_margin_ratio / (self.fut_margin_days as f64) * 100.0
        } else {
            0.0
        };
        let avg_b_if = if self.minvar_days > 0 {
            self.sum_b_if / (self.minvar_days as f64)
        } else {
            0.0
        };
        let avg_b_sm = if self.minvar_days > 0 {
            self.sum_b_sm / (self.minvar_days as f64)
        } else {
            0.0
        };
        ctx.info(&format!(
            "[RISK_SUMMARY] rebal_days={} univ={} sec_match={} avg_alpha_tot={:.2}% avg_def_tot={:.2}% avg_short_if={:.2}% avg_short_icim={:.2}% avg_long_fut={:.2}% avg_held_stocks={:.1} veto_blocked={} avg_beta={:.3} avg_b_if={:.3} avg_b_sm={:.3} minvar_days={} avg_fut_margin={:.1}% max_fut_margin={:.1}% if_days={} icim_days={} long_fut_days={} b300_days={} b852_days={} both_b_days={} rolls={} xfer_to_fut={} xfer_to_stock={}",
            self.rebal_days,
            self.params.universe_index,
            if self.params.sector_match_index != "NONE" {
                self.params.sector_match_index.as_str()
            } else if self.params.match_index_sectors {
                self.params.universe_index.as_str()
            } else {
                "NONE"
            },
            self.sum_alpha_tot_pct / d,
            self.sum_def_tot_pct / d,
            self.sum_short_if_pct / d,
            self.sum_short_icim_pct / d,
            self.sum_long_fut_pct / d,
            self.sum_held_stocks / d,
            self.veto_blocked_sum,
            avg_beta,
            avg_b_if,
            avg_b_sm,
            self.minvar_days,
            avg_fut_margin,
            self.max_fut_margin_ratio * 100.0,
            self.if_days,
            self.icim_days,
            self.long_fut_days,
            self.bear_300_days,
            self.bear_852_days,
            self.both_bear_days,
            self.rolls,
            self.transfers_to_fut,
            self.transfers_to_stock,
        ));
        Ok(())
    }
}

export_strategy!(MfPureAlphaHedged);
