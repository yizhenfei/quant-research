use qsuite_strategy_sdk::*;
use std::collections::{BTreeMap, BTreeSet};

const AMOUNT_WAN_SCALE: f64 = 10_000.0;
const CAP_YI_SCALE: f64 = 100_000_000.0;
const HIST_AMOUNT_LOOKBACK: usize = 20;
const HIST_AMOUNT_MIN_VALID: usize = 10;
const HIST_VOL_LOOKBACK: usize = 21;
const HIST_VOL_MIN_RETURNS: usize = 10;
const MIN_SIGMA: f64 = 0.005;

#[derive(Clone, Copy, PartialEq, Eq, Default)]
enum WeightMode {
    #[default]
    Equal,
    InvVol,
}

#[derive(Clone, Copy, PartialEq, Eq, Default)]
enum TrendMode {
    #[default]
    Single,
    TripleMa,
    DualMaFast,
    DeathCrossFast,
}

#[derive(Default)]
struct CustomStrategy {
    top_k: usize,
    hold_buffer_k: usize,
    rebalance_days: usize,
    max_total_weight_bps: i32,
    min_list_days: i32,
    min_avg_amount_wan: f64,
    min_circ_cap_yi: f64,
    min_price_yuan: f64,
    exclude_star: bool,
    exclude_chinext: bool,
    max_sector_pct: usize,
    weight_mode: WeightMode,
    risk_index: String,
    vol_target_pct: f64,
    vol_lookback: usize,
    vol_min_exposure_pct: i32,
    vol_deadband_pct: i32,
    trend_ma_days: usize,
    trend_def_exposure_pct: i32,
    fast_weight_pct: i32,
    deadband_bps: i32,
    trend_mode: TrendMode,
    triple_tier2_pct: i32,
    triple_tier1_pct: i32,
    triple_tier0_pct: i32,
    dual_rebound_pct: i32,
    dual_pullback_pct: i32,
    dual_bear_pct: i32,
    dc_pullback_pct: i32,
    dc_bear_pct: i32,
    max_stock_beta: f64,
    beta_lookback: usize,
    own_eq_ma_days: usize,
    own_eq_def_pct: i32,
    daily_risk_overlay: bool,
    risk_confirm_days: usize,
    overlay_min_delta_bps: i32,
    defense_idle_share_pct: i32,
    defense_top_k: usize,
    defense_hold_buffer_k: usize,
    defense_risk_index: String,
    defense_trend_ma_days: usize,
    defense_bear_scale_pct: i32,
    staggered_rolling: bool,
    // Runtime state & telemetry
    equity_hist: Vec<f64>,
    tranche_targets: Vec<BTreeMap<Symbol, i32>>,
    tranche_days: usize,
    def_gate_cut_days: usize,
    pending_exp_bps: Option<i32>,
    pending_streak: usize,
    confirmed_exp_bps: Option<i32>,
    last_applied_exp_bps: Option<i32>,
    overlay_scale_days: usize,
    last_vol_exp_pct: Option<f64>,
    rebal_count: usize,
    sum_target_exp_pct: f64,
    min_target_exp_pct: f64,
    sum_defense_exp_pct: f64,
    sum_defense_cnt: usize,
    sum_overlap_cnt: usize,
    defensive_days: usize,
    own_eq_def_days: usize,
    vol_cut_days: usize,
    beta_rejects: usize,
    tier_counts: [usize; 4],
    deadband_skips: usize,
    index_missing_warned: bool,
}

fn parse_param<T: std::str::FromStr>(
    params: &BTreeMap<String, String>,
    key: &str,
    default: &str,
) -> StrategyResult<T> {
    params
        .get(key)
        .map(String::as_str)
        .unwrap_or(default)
        .trim()
        .parse()
        .map_err(|_| format!("无效参数 {key}"))
}

fn parse_bool_flag(
    params: &BTreeMap<String, String>,
    key: &str,
    default: &str,
) -> StrategyResult<bool> {
    let raw = params
        .get(key)
        .map(String::as_str)
        .unwrap_or(default)
        .trim();
    match raw {
        "0" | "false" | "False" => Ok(false),
        "1" | "true" | "True" => Ok(true),
        _ => Err(format!("无效布尔参数 {key}: {raw}")),
    }
}

fn ranked_scores(rows: &[FactorView]) -> Vec<Symbol> {
    let mut scores: Vec<&FactorView> = rows.iter().filter(|f| f.value.is_finite()).collect();
    scores.sort_by(|a, b| b.value.total_cmp(&a.value).then(a.symbol.cmp(&b.symbol)));
    scores.into_iter().map(|f| f.symbol).collect()
}

fn percentile_ranks(rows: &[FactorView]) -> BTreeMap<Symbol, f64> {
    let mut scores: Vec<(Symbol, f64)> = rows
        .iter()
        .filter(|f| f.value.is_finite())
        .map(|f| (f.symbol, f.value))
        .collect();
    scores.sort_by(|a, b| a.1.total_cmp(&b.1).then(a.0.cmp(&b.0)));
    let n = scores.len();
    let mut out: BTreeMap<Symbol, f64> = BTreeMap::new();
    if n == 0 {
        return out;
    }
    let mut i = 0;
    while i < n {
        let mut j = i + 1;
        while j < n && scores[j].1 == scores[i].1 {
            j += 1;
        }
        let avg_rank = 0.5 * ((i + j - 1) as f64 + 1.0) / (n as f64);
        for k in i..j {
            out.insert(scores[k].0, avg_rank);
        }
        i = j;
    }
    out
}

fn blended_ranked_scores(
    sig_rows: &[FactorView],
    fast_rows: &[FactorView],
    fast_weight_pct: i32,
) -> Vec<Symbol> {
    if fast_weight_pct <= 0 || fast_rows.is_empty() {
        return ranked_scores(sig_rows);
    }
    if fast_weight_pct >= 100 {
        return ranked_scores(fast_rows);
    }
    let r_sig = percentile_ranks(sig_rows);
    let r_fast = percentile_ranks(fast_rows);
    let w_f = (fast_weight_pct as f64) / 100.0;
    let w_s = 1.0 - w_f;
    let mut all_syms: BTreeSet<Symbol> = BTreeSet::new();
    all_syms.extend(r_sig.keys().copied());
    all_syms.extend(r_fast.keys().copied());
    let mut combined: Vec<(Symbol, f64)> = Vec::with_capacity(all_syms.len());
    for sym in all_syms {
        let s = r_sig.get(&sym).copied().unwrap_or(0.5);
        let f = r_fast.get(&sym).copied().unwrap_or(0.5);
        combined.push((sym, w_s * s + w_f * f));
    }
    combined.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
    combined.into_iter().map(|(sym, _)| sym).collect()
}

fn is_limit_up_locked(bar: &BarView) -> bool {
    bar.has_price_limit
        && !bar.limit_up.is_none()
        && bar.low == bar.limit_up
        && bar.high == bar.limit_up
}

fn is_limit_down_locked(bar: &BarView) -> bool {
    bar.has_price_limit
        && !bar.limit_down.is_none()
        && bar.high == bar.limit_down
        && bar.low == bar.limit_down
}

fn is_position_locked(pos: &PositionView, bar: Option<&BarView>) -> bool {
    if pos.sellable_qty <= Qty::ZERO {
        return true;
    }
    let Some(bar) = bar else {
        return true;
    };
    bar.trade_status == TradeStatus::Suspended || is_limit_down_locked(bar)
}

fn keep_locked_qty(pos: &PositionView) -> Qty {
    if pos.total_qty.is_none() {
        return Qty::ZERO;
    }
    if pos.sellable_qty.is_none() || pos.sellable_qty <= Qty::ZERO {
        return pos.total_qty;
    }
    let diff = if pos.total_qty.scale() == pos.sellable_qty.scale() {
        (pos.total_qty.raw() - pos.sellable_qty.raw()).max(0)
    } else {
        (pos.total_qty.to_f64() - pos.sellable_qty.to_f64())
            .round()
            .max(0.0) as i64
    };
    Qty::from_raw(diff, pos.total_qty.scale())
}

fn sector_key(ctx: &dyn StrategyContext, symbol: Symbol) -> String {
    ctx.industry(symbol)
        .map(|ind| {
            let s = ind.sector_str();
            if s.is_empty() {
                "__UNKNOWN__".to_string()
            } else {
                s.to_string()
            }
        })
        .unwrap_or_else(|| "__UNKNOWN__".to_string())
}

fn avg_amount_raw(ctx: &dyn StrategyContext, symbol: Symbol) -> Option<f64> {
    let bars = ctx.history(symbol, HIST_AMOUNT_LOOKBACK, AdjustMode::Forward);
    let mut sum = 0.0_f64;
    let mut cnt = 0_usize;
    for b in bars {
        if b.trade_status == TradeStatus::Suspended || b.amount.is_none() {
            continue;
        }
        let amt = b.amount.to_f64();
        if amt.is_finite() && amt >= 0.0 {
            sum += amt;
            cnt += 1;
        }
    }
    if cnt >= HIST_AMOUNT_MIN_VALID {
        Some(sum / cnt as f64)
    } else {
        None
    }
}

fn return_volatility(ctx: &dyn StrategyContext, symbol: Symbol) -> Option<f64> {
    let bars = ctx.history(symbol, HIST_VOL_LOOKBACK, AdjustMode::Forward);
    let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
    for b in bars {
        if b.trade_status == TradeStatus::Suspended || b.close.is_none() || b.close.raw() <= 0 {
            continue;
        }
        closes.push(b.close.to_f64());
    }
    if closes.len() < HIST_VOL_MIN_RETURNS + 1 {
        return None;
    }
    let mut rets: Vec<f64> = Vec::with_capacity(closes.len() - 1);
    for w in closes.windows(2) {
        if w[0] > 0.0 {
            rets.push((w[1] / w[0]) - 1.0);
        }
    }
    if rets.len() < HIST_VOL_MIN_RETURNS {
        return None;
    }
    let mean = rets.iter().sum::<f64>() / rets.len() as f64;
    let var = rets
        .iter()
        .map(|r| {
            let d = *r - mean;
            d * d
        })
        .sum::<f64>()
        / (rets.len() - 1) as f64;
    let sigma = var.sqrt();
    if sigma.is_finite() {
        Some(sigma.max(MIN_SIGMA))
    } else {
        None
    }
}

fn stock_beta_vs_index(
    ctx: &dyn StrategyContext,
    symbol: Symbol,
    lookback: usize,
    idx_rets: &BTreeMap<i32, f64>,
) -> Option<f64> {
    let bars = ctx.history(symbol, lookback + 1, AdjustMode::Forward);
    if bars.len() < 21 {
        return None;
    }
    let mut xs: Vec<f64> = Vec::with_capacity(bars.len());
    let mut ys: Vec<f64> = Vec::with_capacity(bars.len());
    for w in bars.windows(2) {
        let b0 = &w[0];
        let b1 = &w[1];
        if b0.trade_status == TradeStatus::Suspended
            || b1.trade_status == TradeStatus::Suspended
            || b0.close.is_none()
            || b1.close.is_none()
            || b0.close.raw() <= 0
            || b1.close.raw() <= 0
        {
            continue;
        }
        let Some(&idx_r) = idx_rets.get(&b1.trade_date.0) else {
            continue;
        };
        let c0 = b0.close.to_f64();
        let c1 = b1.close.to_f64();
        if c0 <= 0.0 || !c0.is_finite() || !c1.is_finite() || !idx_r.is_finite() {
            continue;
        }
        let stk_r = (c1 / c0) - 1.0;
        if stk_r.is_finite() {
            xs.push(idx_r);
            ys.push(stk_r);
        }
    }
    let n = xs.len();
    if n < 20 {
        return None;
    }
    let nf = n as f64;
    let mean_x = xs.iter().sum::<f64>() / nf;
    let mean_y = ys.iter().sum::<f64>() / nf;
    let mut cov = 0.0_f64;
    let mut var_x = 0.0_f64;
    for (&x, &y) in xs.iter().zip(ys.iter()) {
        let dx = x - mean_x;
        let dy = y - mean_y;
        cov += dx * dy;
        var_x += dx * dx;
    }
    let denom = var_x / nf;
    if denom <= 1e-10 {
        return None;
    }
    let beta = cov / var_x;
    if beta.is_finite() { Some(beta) } else { None }
}

fn current_weight_bps(pos: &PositionView, total_equity: f64) -> i32 {
    if !total_equity.is_finite() || total_equity <= 0.0 || pos.market_value.is_none() {
        return 0;
    }
    let mv = pos.market_value.to_f64();
    if !mv.is_finite() || mv <= 0.0 {
        return 0;
    }
    let bps = (mv * 10_000.0 / total_equity).round();
    bps.clamp(0.0, 10_000.0) as i32
}

impl CustomStrategy {
    fn max_per_sector(&self) -> usize {
        if self.max_sector_pct >= 100 {
            self.top_k
        } else {
            ((self.top_k * self.max_sector_pct) / 100).max(1)
        }
    }

    fn passes_o1_eligible(&self, ctx: &dyn StrategyContext, symbol: Symbol) -> Option<BarView> {
        let info = ctx.security_info(symbol)?;
        if info.security_type != SecurityType::Stock {
            return None;
        }
        let today = ctx.current_date();
        if !info.delist_date.is_none() && info.delist_date <= today {
            return None;
        }
        if info.list_date.is_none() || (today.0 - info.list_date.0) < self.min_list_days {
            return None;
        }
        if self.exclude_star && info.board == Board::Star {
            return None;
        }
        if self.exclude_chinext && info.board == Board::ChiNext {
            return None;
        }

        let bar = ctx.bar(symbol)?;
        if bar.trade_status == TradeStatus::Suspended || bar.risk_status != RiskStatus::Normal {
            return None;
        }
        if bar.close.is_none() || bar.close.raw() <= 0 {
            return None;
        }
        if self.min_price_yuan > 0.0 && bar.close.to_f64() < self.min_price_yuan {
            return None;
        }
        if self.min_circ_cap_yi > 0.0 {
            let sc = ctx.share_capital(symbol)?;
            if sc.circulating_market_cap.is_none() {
                return None;
            }
            if sc.circulating_market_cap.to_f64() < self.min_circ_cap_yi * CAP_YI_SCALE {
                return None;
            }
        }
        Some(bar)
    }

    fn check_base_eligible(&self, ctx: &dyn StrategyContext, symbol: Symbol) -> Option<BarView> {
        let bar = self.passes_o1_eligible(ctx, symbol)?;
        if self.min_avg_amount_wan > 0.0 {
            let avg_amt = avg_amount_raw(ctx, symbol)?;
            if avg_amt < self.min_avg_amount_wan * AMOUNT_WAN_SCALE {
                return None;
            }
        }
        Some(bar)
    }

    fn compute_index_returns_map(&self, ctx: &dyn StrategyContext) -> BTreeMap<i32, f64> {
        let mut out: BTreeMap<i32, f64> = BTreeMap::new();
        let Some(idx_sym) = Symbol::parse(&self.risk_index) else {
            return out;
        };
        let bars = ctx.index_history(idx_sym, self.beta_lookback + 1);
        for w in bars.windows(2) {
            let b0 = &w[0];
            let b1 = &w[1];
            if b0.close.is_none() || b1.close.is_none() || b0.close.raw() <= 0 || b1.close.raw() <= 0
            {
                continue;
            }
            let c0 = b0.close.to_f64();
            let c1 = b1.close.to_f64();
            if c0 > 0.0 && c0.is_finite() && c1.is_finite() {
                let r = (c1 / c0) - 1.0;
                if r.is_finite() {
                    out.insert(b1.trade_date.0, r);
                }
            }
        }
        out
    }

    fn compute_target_exposure_bps(&mut self, ctx: &mut dyn StrategyContext) -> i32 {
        let max_exp_bps = self.max_total_weight_bps;
        let max_exp_pct = max_exp_bps as f64 / 100.0;
        let use_triple = self.trend_mode == TrendMode::TripleMa;
        let use_dual = self.trend_mode == TrendMode::DualMaFast;
        let use_dc = self.trend_mode == TrendMode::DeathCrossFast;
        let mut target_bps = max_exp_bps;

        if self.own_eq_ma_days > 0 && self.equity_hist.len() >= self.own_eq_ma_days {
            let slice = &self.equity_hist[self.equity_hist.len() - self.own_eq_ma_days..];
            let ma = slice.iter().sum::<f64>() / (self.own_eq_ma_days as f64);
            let cur = *slice.last().unwrap();
            if cur < ma {
                let own_bps = (self.own_eq_def_pct * 100).clamp(0, max_exp_bps);
                target_bps = target_bps.min(own_bps);
                self.own_eq_def_days += 1;
            }
        }

        if self.vol_target_pct <= 0.0
            && self.trend_ma_days == 0
            && !use_triple
            && !use_dual
            && !use_dc
        {
            return target_bps;
        }

        let Some(idx_sym) = Symbol::parse(&self.risk_index) else {
            if !self.index_missing_warned {
                self.index_missing_warned = true;
                ctx.warn(&format!("[RISK_OVERLAY] 无效指数代码: {}", self.risk_index));
            }
            return target_bps;
        };

        if self.vol_target_pct > 0.0 {
            let need = self.vol_lookback + 1;
            let bars = ctx.index_history(idx_sym, need);
            let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
            for b in bars {
                if !b.close.is_none() && b.close.raw() > 0 {
                    closes.push(b.close.to_f64());
                }
            }
            if closes.len() >= 11 {
                let mut sum_sq = 0.0_f64;
                let mut cnt = 0_usize;
                for w in closes.windows(2) {
                    if w[0] > 0.0 {
                        let r = (w[1] / w[0]) - 1.0;
                        let d = r.min(0.0);
                        sum_sq += d * d;
                        cnt += 1;
                    }
                }
                if cnt > 0 {
                    let down_vol_pct = (2.0 * 252.0 * sum_sq / cnt as f64).sqrt() * 100.0;
                    let raw_exp_pct = if down_vol_pct > 0.01 {
                        (self.vol_target_pct / down_vol_pct * 100.0)
                            .clamp(self.vol_min_exposure_pct as f64, max_exp_pct)
                    } else {
                        max_exp_pct
                    };
                    let exp_pct = match self.last_vol_exp_pct {
                        None => raw_exp_pct,
                        Some(prev) => {
                            let to_full = raw_exp_pct >= max_exp_pct - 0.1 && prev < max_exp_pct - 0.1;
                            if to_full || (raw_exp_pct - prev).abs() >= self.vol_deadband_pct as f64 {
                                raw_exp_pct
                            } else {
                                prev
                            }
                        }
                    };
                    self.last_vol_exp_pct = Some(exp_pct);
                    if exp_pct < max_exp_pct - 0.1 {
                        self.vol_cut_days += 1;
                    }
                    let vol_bps = (exp_pct * 100.0).round() as i32;
                    target_bps = target_bps.min(vol_bps.clamp(0, max_exp_bps));
                }
            } else if !self.index_missing_warned && ctx.trade_day_index() >= 25 {
                self.index_missing_warned = true;
                ctx.warn(&format!(
                    "[RISK_OVERLAY] 指数历史不足: {} bars={} day={}",
                    self.risk_index,
                    closes.len(),
                    ctx.trade_day_index()
                ));
            }
        }

        if use_dc {
            let bars = ctx.index_history(idx_sym, 60);
            let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
            for b in bars {
                if !b.close.is_none() && b.close.raw() > 0 {
                    closes.push(b.close.to_f64());
                }
            }
            if closes.len() >= 20 {
                let last_close = *closes.last().unwrap();
                let ma20 = closes[closes.len() - 20..].iter().sum::<f64>() / 20.0;
                let ma60 = if closes.len() >= 60 {
                    closes[closes.len() - 60..].iter().sum::<f64>() / 60.0
                } else {
                    ma20
                };
                let (tier, tier_bps) = if last_close >= ma20 {
                    (3_usize, max_exp_bps)
                } else if ma20 >= ma60 {
                    (1_usize, (self.dc_pullback_pct * 100).clamp(0, max_exp_bps))
                } else {
                    (0_usize, (self.dc_bear_pct * 100).clamp(0, max_exp_bps))
                };
                self.tier_counts[tier] += 1;
                if tier < 3 {
                    self.defensive_days += 1;
                }
                target_bps = target_bps.min(tier_bps);
            } else if !self.index_missing_warned && ctx.trade_day_index() >= 25 {
                self.index_missing_warned = true;
                ctx.warn(&format!(
                    "[RISK_OVERLAY] death_cross_fast 历史不足: {} bars={}",
                    self.risk_index,
                    closes.len()
                ));
            }
        } else if use_dual {
            let bars = ctx.index_history(idx_sym, 60);
            let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
            for b in bars {
                if !b.close.is_none() && b.close.raw() > 0 {
                    closes.push(b.close.to_f64());
                }
            }
            if closes.len() >= 20 {
                let last_close = *closes.last().unwrap();
                let ma20 = closes[closes.len() - 20..].iter().sum::<f64>() / 20.0;
                let above20 = last_close >= ma20;
                let above60 = if closes.len() >= 60 {
                    let ma60 = closes[closes.len() - 60..].iter().sum::<f64>() / 60.0;
                    last_close >= ma60
                } else {
                    above20
                };
                let (tier, tier_bps) = match (above20, above60) {
                    (true, true) => (3_usize, max_exp_bps),
                    (true, false) => (2_usize, (self.dual_rebound_pct * 100).clamp(0, max_exp_bps)),
                    (false, true) => (1_usize, (self.dual_pullback_pct * 100).clamp(0, max_exp_bps)),
                    (false, false) => (0_usize, (self.dual_bear_pct * 100).clamp(0, max_exp_bps)),
                };
                self.tier_counts[tier] += 1;
                if tier < 3 {
                    self.defensive_days += 1;
                }
                target_bps = target_bps.min(tier_bps);
            } else if !self.index_missing_warned && ctx.trade_day_index() >= 25 {
                self.index_missing_warned = true;
                ctx.warn(&format!(
                    "[RISK_OVERLAY] dual_ma_fast 历史不足: {} bars={}",
                    self.risk_index,
                    closes.len()
                ));
            }
        } else if use_triple {
            let bars = ctx.index_history(idx_sym, 120);
            let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
            for b in bars {
                if !b.close.is_none() && b.close.raw() > 0 {
                    closes.push(b.close.to_f64());
                }
            }
            if closes.len() >= 20 {
                let last_close = *closes.last().unwrap();
                let mut avail = 0_usize;
                let mut above = 0_usize;
                for w in [20_usize, 60, 120] {
                    if closes.len() >= w {
                        avail += 1;
                        let slice = &closes[closes.len() - w..];
                        let ma = slice.iter().sum::<f64>() / (w as f64);
                        if last_close >= ma {
                            above += 1;
                        }
                    }
                }
                let tier = if avail == 3 {
                    above
                } else if avail == 2 {
                    match above {
                        2 => 3,
                        1 => 2,
                        _ => 0,
                    }
                } else if above == 1 {
                    3
                } else {
                    1
                };
                self.tier_counts[tier.min(3)] += 1;
                let tier_bps = match tier {
                    3 => max_exp_bps,
                    2 => (self.triple_tier2_pct * 100).clamp(0, max_exp_bps),
                    1 => (self.triple_tier1_pct * 100).clamp(0, max_exp_bps),
                    _ => (self.triple_tier0_pct * 100).clamp(0, max_exp_bps),
                };
                if tier < 3 {
                    self.defensive_days += 1;
                }
                target_bps = target_bps.min(tier_bps);
            } else if !self.index_missing_warned && ctx.trade_day_index() >= 25 {
                self.index_missing_warned = true;
                ctx.warn(&format!(
                    "[RISK_OVERLAY] triple_ma 历史不足: {} bars={}",
                    self.risk_index,
                    closes.len()
                ));
            }
        } else if self.trend_ma_days > 0 {
            let bars = ctx.index_history(idx_sym, self.trend_ma_days);
            let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
            for b in bars {
                if !b.close.is_none() && b.close.raw() > 0 {
                    closes.push(b.close.to_f64());
                }
            }
            if closes.len() >= self.trend_ma_days {
                let ma = closes.iter().sum::<f64>() / closes.len() as f64;
                let last_close = *closes.last().unwrap();
                if last_close < ma {
                    let trend_bps = (self.trend_def_exposure_pct * 100).clamp(0, max_exp_bps);
                    target_bps = target_bps.min(trend_bps);
                    self.defensive_days += 1;
                }
            } else if !self.index_missing_warned && ctx.trade_day_index() >= self.trend_ma_days + 5 {
                self.index_missing_warned = true;
                ctx.warn(&format!(
                    "[RISK_OVERLAY] 均线历史不足: {} bars={} need={}",
                    self.risk_index,
                    closes.len(),
                    self.trend_ma_days
                ));
            }
        }

        target_bps
    }

    fn compute_target_weights_bps(
        &self,
        ctx: &dyn StrategyContext,
        adjustable: &[Symbol],
        avail_bps: i32,
    ) -> BTreeMap<Symbol, i32> {
        let mut weights: BTreeMap<Symbol, i32> = BTreeMap::new();
        let n = adjustable.len();
        if n == 0 || avail_bps <= 0 {
            return weights;
        }
        match self.weight_mode {
            WeightMode::Equal => {
                let per_bps = avail_bps / n as i32;
                if per_bps > 0 {
                    for &sym in adjustable {
                        weights.insert(sym, per_bps);
                    }
                }
            }
            WeightMode::InvVol => {
                let mut sigmas: Vec<Option<f64>> = Vec::with_capacity(n);
                let mut valid: Vec<f64> = Vec::with_capacity(n);
                for &sym in adjustable {
                    let s = return_volatility(ctx, sym);
                    if let Some(v) = s {
                        valid.push(v);
                    }
                    sigmas.push(s);
                }
                let fallback = if valid.is_empty() {
                    0.025
                } else {
                    valid.sort_by(|a, b| a.total_cmp(b));
                    valid[valid.len() / 2]
                };
                let raw: Vec<f64> = sigmas
                    .into_iter()
                    .map(|s| 1.0 / s.unwrap_or(fallback).max(MIN_SIGMA))
                    .collect();
                let mean_raw = raw.iter().sum::<f64>() / n as f64;
                let clipped: Vec<f64> = raw
                    .into_iter()
                    .map(|w| (w / mean_raw).clamp(0.5, 1.5))
                    .collect();
                let sum_clipped: f64 = clipped.iter().sum();
                if sum_clipped <= 0.0 || !sum_clipped.is_finite() {
                    let per_bps = avail_bps / n as i32;
                    for &sym in adjustable {
                        weights.insert(sym, per_bps);
                    }
                } else {
                    let mut used = 0_i32;
                    for (&sym, w) in adjustable.iter().zip(clipped.iter()) {
                        let bps = ((avail_bps as f64) * (w / sum_clipped)).floor() as i32;
                        let bps = bps.max(0);
                        used += bps;
                        if bps > 0 {
                            weights.insert(sym, bps);
                        }
                    }
                    let _ = used;
                }
            }
        }
        weights
    }

    #[allow(clippy::too_many_arguments)]
    fn select_sleeve_symbols(
        &mut self,
        ctx: &dyn StrategyContext,
        ranked: &[Symbol],
        held: &BTreeSet<Symbol>,
        locked: &BTreeSet<Symbol>,
        top_k: usize,
        hold_buffer_k: usize,
        max_per_sec: usize,
        beta_filter_active: bool,
        idx_rets: &BTreeMap<i32, f64>,
    ) -> BTreeSet<Symbol> {
        let mut selected: BTreeSet<Symbol> = BTreeSet::new();
        let mut sector_counts: BTreeMap<String, usize> = BTreeMap::new();
        let mut eligible: Vec<(Symbol, BarView)> = Vec::with_capacity(hold_buffer_k + 64);
        let mut retained_done = false;
        let mut filled_count = 0_usize;

        for &sym in ranked {
            if retained_done && filled_count >= top_k {
                break;
            }
            if locked.contains(&sym) {
                continue;
            }
            let Some(bar) = self.check_base_eligible(ctx, sym) else {
                continue;
            };
            if beta_filter_active {
                match stock_beta_vs_index(ctx, sym, self.beta_lookback, idx_rets) {
                    Some(b) if b <= self.max_stock_beta => {}
                    _ => {
                        self.beta_rejects += 1;
                        continue;
                    }
                }
            }
            eligible.push((sym, bar));

            if !retained_done && eligible.len() >= hold_buffer_k {
                retained_done = true;
                for &(esym, _) in eligible.iter().take(hold_buffer_k) {
                    if selected.len() >= top_k {
                        break;
                    }
                    if selected.contains(&esym) || !held.contains(&esym) {
                        continue;
                    }
                    let sec = sector_key(ctx, esym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(esym);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                    }
                }
                for &(esym, ebar) in &eligible {
                    if selected.len() >= top_k {
                        break;
                    }
                    if selected.contains(&esym) || is_limit_up_locked(&ebar) {
                        continue;
                    }
                    let sec = sector_key(ctx, esym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(esym);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                    }
                }
                filled_count = selected.len();
            } else if retained_done && !selected.contains(&sym) && !is_limit_up_locked(&bar) {
                let sec = sector_key(ctx, sym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(sym);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                    filled_count = selected.len();
                }
            }
        }

        if !retained_done {
            for &(esym, _) in &eligible {
                if selected.len() >= top_k {
                    break;
                }
                if selected.contains(&esym) || !held.contains(&esym) {
                    continue;
                }
                let sec = sector_key(ctx, esym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(esym);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                }
            }
            for &(esym, ebar) in &eligible {
                if selected.len() >= top_k {
                    break;
                }
                if selected.contains(&esym) || is_limit_up_locked(&ebar) {
                    continue;
                }
                let sec = sector_key(ctx, esym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(esym);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                }
            }
        }

        selected
    }

    fn compute_defense_bps(&mut self, ctx: &mut dyn StrategyContext, offense_bps: i32) -> i32 {
        if self.defense_idle_share_pct <= 0 {
            return 0;
        }
        let idle_bps = (self.max_total_weight_bps - offense_bps).max(0);
        let mut defense_bps = (idle_bps * self.defense_idle_share_pct) / 100;
        if defense_bps > 0
            && !self.defense_risk_index.is_empty()
            && self.defense_trend_ma_days > 0
        {
            if let Some(def_idx_sym) = Symbol::parse(&self.defense_risk_index) {
                let bars = ctx.index_history(def_idx_sym, self.defense_trend_ma_days);
                let mut closes: Vec<f64> = Vec::with_capacity(bars.len());
                for b in bars {
                    if !b.close.is_none() && b.close.raw() > 0 {
                        closes.push(b.close.to_f64());
                    }
                }
                if closes.len() >= self.defense_trend_ma_days {
                    let ma = closes.iter().sum::<f64>() / closes.len() as f64;
                    let last_close = *closes.last().unwrap();
                    if last_close < ma {
                        defense_bps = (defense_bps * self.defense_bear_scale_pct) / 100;
                        self.def_gate_cut_days += 1;
                    }
                }
            } else if !self.index_missing_warned {
                self.index_missing_warned = true;
                ctx.warn(&format!(
                    "[DEFENSE_GATE] 无效防御门控指数代码: {}",
                    self.defense_risk_index
                ));
            }
        }
        defense_bps.max(0)
    }

    fn execute_target_weights(
        &mut self,
        ctx: &mut dyn StrategyContext,
        target_weights: &BTreeMap<Symbol, i32>,
        held: &BTreeSet<Symbol>,
        locked: &BTreeSet<Symbol>,
        pos_map: &BTreeMap<Symbol, PositionView>,
        total_equity: f64,
    ) -> StrategyResult<()> {
        // Pass 1: Liquidations
        for &sym in held {
            if locked.contains(&sym) {
                continue;
            }
            if target_weights.get(&sym).copied().unwrap_or(0) <= 0
                && let Some(pos) = pos_map.get(&sym)
            {
                let bar = ctx.bar(sym);
                if !is_position_locked(pos, bar.as_ref()) {
                    let keep = keep_locked_qty(pos);
                    ctx.order_target_qty(sym, keep, OrderType::Market)?;
                }
            }
        }

        // Pass 2: Trims
        let sum_target_bps: i32 = target_weights.values().copied().filter(|&v| v > 0).sum();
        let trim_db = if sum_target_bps >= 9000 {
            self.deadband_bps / 2
        } else {
            self.deadband_bps
        };
        for (&sym, &bps) in target_weights {
            if bps <= 0 || locked.contains(&sym) {
                continue;
            }
            if let Some(pos) = pos_map.get(&sym) {
                let cur_bps = current_weight_bps(pos, total_equity);
                if bps < cur_bps {
                    if cur_bps - bps < trim_db {
                        self.deadband_skips += 1;
                    } else {
                        ctx.order_target_weight_bps(sym, bps, OrderType::Market)?;
                    }
                }
            }
        }

        // Pass 3: Buys / Adds
        for (&sym, &bps) in target_weights {
            if bps <= 0 || locked.contains(&sym) {
                continue;
            }
            if let Some(pos) = pos_map.get(&sym) {
                let cur_bps = current_weight_bps(pos, total_equity);
                if bps > cur_bps {
                    if bps - cur_bps < self.deadband_bps {
                        self.deadband_skips += 1;
                    } else {
                        ctx.order_target_weight_bps(sym, bps, OrderType::Market)?;
                    }
                }
            } else {
                ctx.order_target_weight_bps(sym, bps, OrderType::Market)?;
            }
        }

        Ok(())
    }
}

impl Strategy for CustomStrategy {
    fn metadata(&self) -> StrategyMeta {
        StrategyMeta {
            name: "mf5d_risk_rebalance".into(),
            version: "1.0.0".into(),
            description: "Study 5 多因子5日换仓 R6 组合构建与风险预算策略（abi-v3）".into(),
        }
    }

    fn init(
        &mut self,
        _ctx: &mut dyn StrategyContext,
        params: &BTreeMap<String, String>,
    ) -> StrategyResult<()> {
        self.top_k = parse_param(params, "top_k", "30")?;
        self.hold_buffer_k = parse_param(params, "hold_buffer_k", "75")?;
        self.rebalance_days = parse_param(params, "rebalance_days", "5")?;
        self.max_total_weight_bps = parse_param(params, "max_total_weight_bps", "9500")?;
        self.min_list_days = parse_param(params, "min_list_days", "60")?;
        self.min_avg_amount_wan = parse_param(params, "min_avg_amount_wan", "3000")?;
        self.min_circ_cap_yi = parse_param(params, "min_circ_cap_yi", "20")?;
        self.min_price_yuan = parse_param(params, "min_price_yuan", "2.0")?;
        self.exclude_star = parse_bool_flag(params, "exclude_star", "1")?;
        self.exclude_chinext = parse_bool_flag(params, "exclude_chinext", "0")?;
        self.max_sector_pct = parse_param(params, "max_sector_pct", "20")?;
        let wm = params
            .get("weight_mode")
            .map(String::as_str)
            .unwrap_or("equal")
            .trim();
        self.weight_mode = match wm {
            "equal" => WeightMode::Equal,
            "inv_vol" => WeightMode::InvVol,
            _ => return Err(format!("无效 weight_mode: {wm}")),
        };
        self.risk_index = params
            .get("risk_index")
            .map(String::as_str)
            .unwrap_or("000852.SH")
            .trim()
            .to_string();
        self.vol_target_pct = parse_param(params, "vol_target_pct", "0")?;
        self.vol_lookback = parse_param(params, "vol_lookback", "20")?;
        self.vol_min_exposure_pct = parse_param(params, "vol_min_exposure_pct", "20")?;
        self.vol_deadband_pct = parse_param(params, "vol_deadband_pct", "10")?;
        self.trend_ma_days = parse_param(params, "trend_ma_days", "0")?;
        self.trend_def_exposure_pct = parse_param(params, "trend_def_exposure_pct", "40")?;
        self.fast_weight_pct = parse_param(params, "fast_weight_pct", "0")?;
        self.deadband_bps = parse_param(params, "deadband_bps", "0")?;
        let tm = params
            .get("trend_mode")
            .map(String::as_str)
            .unwrap_or("single")
            .trim();
        self.trend_mode = match tm {
            "single" => TrendMode::Single,
            "triple_ma" => TrendMode::TripleMa,
            "dual_ma_fast" => TrendMode::DualMaFast,
            "death_cross_fast" => TrendMode::DeathCrossFast,
            _ => return Err(format!("无效 trend_mode: {tm}")),
        };
        self.triple_tier2_pct = parse_param(params, "triple_tier2_pct", "70")?;
        self.triple_tier1_pct = parse_param(params, "triple_tier1_pct", "40")?;
        self.triple_tier0_pct = parse_param(params, "triple_tier0_pct", "15")?;
        self.dual_rebound_pct = parse_param(params, "dual_rebound_pct", "75")?;
        self.dual_pullback_pct = parse_param(params, "dual_pullback_pct", "70")?;
        self.dual_bear_pct = parse_param(params, "dual_bear_pct", "25")?;
        self.dc_pullback_pct = parse_param(params, "dc_pullback_pct", "75")?;
        self.dc_bear_pct = parse_param(params, "dc_bear_pct", "15")?;
        self.max_stock_beta = parse_param(params, "max_stock_beta", "0")?;
        self.beta_lookback = parse_param(params, "beta_lookback", "60")?;
        self.own_eq_ma_days = parse_param(params, "own_eq_ma_days", "0")?;
        self.own_eq_def_pct = parse_param(params, "own_eq_def_pct", "30")?;
        self.daily_risk_overlay = parse_bool_flag(params, "daily_risk_overlay", "0")?;
        self.risk_confirm_days = parse_param(params, "risk_confirm_days", "2")?;
        self.overlay_min_delta_bps = parse_param(params, "overlay_min_delta_bps", "2000")?;
        self.defense_idle_share_pct = parse_param(params, "defense_idle_share_pct", "0")?;
        self.defense_top_k = parse_param(params, "defense_top_k", "25")?;
        self.defense_hold_buffer_k = parse_param(params, "defense_hold_buffer_k", "75")?;
        self.defense_risk_index = params
            .get("defense_risk_index")
            .map(String::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        self.defense_trend_ma_days = parse_param(params, "defense_trend_ma_days", "0")?;
        self.defense_bear_scale_pct = parse_param(params, "defense_bear_scale_pct", "100")?;
        self.staggered_rolling = parse_bool_flag(params, "staggered_rolling", "0")?;

        self.min_target_exp_pct = self.max_total_weight_bps as f64 / 100.0;

        if self.rebalance_days == 0
            || self.top_k == 0
            || !(0..=10_000).contains(&self.max_total_weight_bps)
            || self.hold_buffer_k < self.top_k
            || self.min_list_days < 0
            || !(1..=100).contains(&self.max_sector_pct)
            || !self.min_avg_amount_wan.is_finite()
            || self.min_avg_amount_wan < 0.0
            || !self.min_circ_cap_yi.is_finite()
            || self.min_circ_cap_yi < 0.0
            || !self.min_price_yuan.is_finite()
            || self.min_price_yuan < 0.0
            || !self.vol_target_pct.is_finite()
            || self.vol_target_pct < 0.0
            || self.vol_lookback < 10
            || !(0..=100).contains(&self.vol_min_exposure_pct)
            || !(0..=100).contains(&self.vol_deadband_pct)
            || !(0..=100).contains(&self.trend_def_exposure_pct)
            || !(0..=100).contains(&self.fast_weight_pct)
            || !(0..=10_000).contains(&self.deadband_bps)
            || !(0..=100).contains(&self.triple_tier2_pct)
            || !(0..=100).contains(&self.triple_tier1_pct)
            || !(0..=100).contains(&self.triple_tier0_pct)
            || !(0..=100).contains(&self.dual_rebound_pct)
            || !(0..=100).contains(&self.dual_pullback_pct)
            || !(0..=100).contains(&self.dual_bear_pct)
            || !(0..=100).contains(&self.dc_pullback_pct)
            || !(0..=100).contains(&self.dc_bear_pct)
            || !self.max_stock_beta.is_finite()
            || self.max_stock_beta < 0.0
            || self.beta_lookback < 20
            || !(0..=100).contains(&self.own_eq_def_pct)
            || self.risk_confirm_days == 0
            || !(0..=10_000).contains(&self.overlay_min_delta_bps)
            || !(0..=100).contains(&self.defense_idle_share_pct)
            || self.defense_top_k == 0
            || self.defense_hold_buffer_k < self.defense_top_k
            || !(0..=100).contains(&self.defense_bear_scale_pct)
        {
            return Err("策略参数超出范围".into());
        }
        self.tranche_targets = vec![BTreeMap::new(); self.rebalance_days];
        Ok(())
    }

    fn on_bar_close(&mut self, ctx: &mut dyn StrategyContext) -> StrategyResult<()> {
        let account = ctx.account();
        let total_equity = if account.total_equity.is_none() {
            0.0
        } else {
            account.total_equity.to_f64()
        };
        if total_equity.is_finite() && total_equity > 0.0 {
            self.equity_hist.push(total_equity);
        }

        let is_rebal = ctx.trade_day_index().is_multiple_of(self.rebalance_days);

        let target_exp_bps = if self.staggered_rolling {
            self.compute_target_exposure_bps(ctx)
        } else if !self.daily_risk_overlay {
            if !is_rebal {
                return Ok(());
            }
            self.compute_target_exposure_bps(ctx)
        } else {
            let raw_exp_bps = self.compute_target_exposure_bps(ctx);
            match self.confirmed_exp_bps {
                None => {
                    self.confirmed_exp_bps = Some(raw_exp_bps);
                    self.pending_exp_bps = None;
                    self.pending_streak = 0;
                }
                Some(conf) => {
                    if raw_exp_bps == conf {
                        self.pending_exp_bps = None;
                        self.pending_streak = 0;
                    } else if self.pending_exp_bps == Some(raw_exp_bps) {
                        self.pending_streak += 1;
                    } else {
                        self.pending_exp_bps = Some(raw_exp_bps);
                        self.pending_streak = 1;
                    }
                    if self.pending_streak >= self.risk_confirm_days {
                        self.confirmed_exp_bps = Some(raw_exp_bps);
                        self.pending_exp_bps = None;
                        self.pending_streak = 0;
                    }
                }
            }
            let conf_bps = self.confirmed_exp_bps.unwrap_or(self.max_total_weight_bps);
            if !is_rebal {
                let should_scale = self
                    .last_applied_exp_bps
                    .is_some_and(|prev| (conf_bps - prev).abs() >= self.overlay_min_delta_bps);
                if should_scale {
                    let positions: Vec<PositionView> = ctx
                        .positions()
                        .iter()
                        .filter(|p| p.total_qty > Qty::ZERO)
                        .copied()
                        .collect();
                    let mut locked_bps: i32 = 0;
                    let mut cur_adj_bps: i32 = 0;
                    let mut adj: Vec<(PositionView, i32, Option<BarView>)> = Vec::new();
                    for pos in positions {
                        let bar = ctx.bar(pos.symbol);
                        let cur_bps = current_weight_bps(&pos, total_equity);
                        if is_position_locked(&pos, bar.as_ref()) {
                            locked_bps = locked_bps.saturating_add(cur_bps);
                        } else {
                            cur_adj_bps = cur_adj_bps.saturating_add(cur_bps);
                            adj.push((pos, cur_bps, bar));
                        }
                    }
                    let avail_bps = (conf_bps - locked_bps).max(0);
                    if cur_adj_bps > 0 {
                        let scale = avail_bps as f64 / cur_adj_bps as f64;
                        for (pos, cur_bps, bar) in adj {
                            let new_bps = ((cur_bps as f64) * scale).floor() as i32;
                            if new_bps > cur_bps
                                && bar.as_ref().is_some_and(is_limit_up_locked)
                            {
                                continue;
                            }
                            if (new_bps - cur_bps).abs() < 25 {
                                continue;
                            }
                            if new_bps <= 0 {
                                let keep = keep_locked_qty(&pos);
                                ctx.order_target_qty(pos.symbol, keep, OrderType::Market)?;
                            } else {
                                ctx.order_target_weight_bps(
                                    pos.symbol,
                                    new_bps,
                                    OrderType::Market,
                                )?;
                            }
                        }
                    }
                    self.last_applied_exp_bps = Some(conf_bps);
                    self.overlay_scale_days += 1;
                }
                return Ok(());
            }
            conf_bps
        };

        self.last_applied_exp_bps = Some(target_exp_bps);
        let target_exp_pct = target_exp_bps as f64 / 100.0;
        self.rebal_count += 1;
        self.sum_target_exp_pct += target_exp_pct;
        if target_exp_pct < self.min_target_exp_pct {
            self.min_target_exp_pct = target_exp_pct;
        }

        let positions: Vec<PositionView> = ctx
            .positions()
            .iter()
            .filter(|p| p.total_qty > Qty::ZERO)
            .copied()
            .collect();
        let pos_map: BTreeMap<Symbol, PositionView> =
            positions.iter().map(|p| (p.symbol, *p)).collect();
        let held: BTreeSet<Symbol> = pos_map.keys().copied().collect();

        let mut selected: BTreeSet<Symbol> = BTreeSet::new();
        let mut locked: BTreeSet<Symbol> = BTreeSet::new();
        let mut sector_counts: BTreeMap<String, usize> = BTreeMap::new();
        let mut locked_bps: i32 = 0;

        for pos in &positions {
            let bar = ctx.bar(pos.symbol);
            if is_position_locked(pos, bar.as_ref()) {
                locked.insert(pos.symbol);
                selected.insert(pos.symbol);
                let sec = sector_key(ctx, pos.symbol);
                *sector_counts.entry(sec).or_insert(0) += 1;
                locked_bps = locked_bps.saturating_add(current_weight_bps(pos, total_equity));
            }
        }

        let max_per_sec = self.max_per_sector();
        let ranked = blended_ranked_scores(
            ctx.factors("signal"),
            ctx.factors("fast"),
            self.fast_weight_pct,
        );

        let idx_rets = if self.max_stock_beta > 0.0 {
            self.compute_index_returns_map(ctx)
        } else {
            BTreeMap::new()
        };
        let beta_filter_active = self.max_stock_beta > 0.0 && idx_rets.len() >= 20;

        if self.staggered_rolling {
            let offense_bps = target_exp_bps.clamp(0, self.max_total_weight_bps);
            let defense_bps = self.compute_defense_bps(ctx, offense_bps);
            let idx = self.tranche_days % self.rebalance_days;
            let prev_tranche_held: BTreeSet<Symbol> =
                self.tranche_targets[idx].keys().copied().collect();
            let empty_locked: BTreeSet<Symbol> = BTreeSet::new();

            let offense_selected = self.select_sleeve_symbols(
                ctx,
                &ranked,
                &prev_tranche_held,
                &empty_locked,
                self.top_k,
                self.hold_buffer_k,
                max_per_sec,
                beta_filter_active,
                &idx_rets,
            );

            let defense_selected = if defense_bps > 0 {
                let def_rows = ctx.factors("defense");
                if def_rows.is_empty() {
                    ctx.warn("[DEFENSE_SLEEVE] defense_idle_share_pct > 0 但 defense 槽位为空");
                    BTreeSet::new()
                } else {
                    let def_ranked = ranked_scores(def_rows);
                    let def_max_per_sec = if self.max_sector_pct >= 100 {
                        self.defense_top_k
                    } else {
                        ((self.defense_top_k * self.max_sector_pct) / 100).max(1)
                    };
                    self.select_sleeve_symbols(
                        ctx,
                        &def_ranked,
                        &prev_tranche_held,
                        &empty_locked,
                        self.defense_top_k,
                        self.defense_hold_buffer_k,
                        def_max_per_sec,
                        false,
                        &idx_rets,
                    )
                }
            } else {
                BTreeSet::new()
            };

            let off_vec: Vec<Symbol> = offense_selected.iter().copied().collect();
            let def_vec: Vec<Symbol> = defense_selected.iter().copied().collect();
            let off_w = self.compute_target_weights_bps(ctx, &off_vec, offense_bps);
            let def_w = self.compute_target_weights_bps(ctx, &def_vec, defense_bps);

            let mut overlap_cnt = 0_usize;
            let mut new_tranche: BTreeMap<Symbol, i32> = BTreeMap::new();
            for (sym, bps) in off_w {
                if bps > 0 {
                    *new_tranche.entry(sym).or_insert(0) += bps;
                }
            }
            for (sym, bps) in def_w {
                if bps > 0 {
                    if new_tranche.contains_key(&sym) {
                        overlap_cnt += 1;
                    }
                    *new_tranche.entry(sym).or_insert(0) += bps;
                }
            }

            self.sum_defense_exp_pct += defense_bps as f64 / 100.0;
            self.sum_defense_cnt += defense_selected.len();
            self.sum_overlap_cnt += overlap_cnt;

            self.tranche_targets[idx] = new_tranche;
            self.tranche_days += 1;

            let active_n = self.tranche_days.min(self.rebalance_days);
            let mut sum_map: BTreeMap<Symbol, i64> = BTreeMap::new();
            for t in 0..active_n {
                for (&sym, &w) in &self.tranche_targets[t] {
                    if w > 0 {
                        *sum_map.entry(sym).or_insert(0) += w as i64;
                    }
                }
            }

            let mut agg_weights: BTreeMap<Symbol, i32> = BTreeMap::new();
            for (sym, sw) in sum_map {
                if locked.contains(&sym) {
                    continue;
                }
                let avg_bps = (sw / active_n as i64) as i32;
                if avg_bps > 0 {
                    agg_weights.insert(sym, avg_bps);
                }
            }

            let max_avail = (self.max_total_weight_bps - locked_bps).max(0);
            let agg_sum: i64 = agg_weights.values().map(|&v| v as i64).sum();
            if agg_sum > max_avail as i64 && agg_sum > 0 {
                let scale = max_avail as f64 / agg_sum as f64;
                for v in agg_weights.values_mut() {
                    *v = ((*v as f64) * scale).floor() as i32;
                }
                agg_weights.retain(|_, v| *v > 0);
            }

            self.execute_target_weights(ctx, &agg_weights, &held, &locked, &pos_map, total_equity)?;
            return Ok(());
        }

        if self.defense_idle_share_pct > 0 {
            let offense_bps = target_exp_bps.clamp(0, self.max_total_weight_bps);
            let defense_bps = self.compute_defense_bps(ctx, offense_bps);
            let total_target_bps = offense_bps + defense_bps;

            let offense_selected = self.select_sleeve_symbols(
                ctx,
                &ranked,
                &held,
                &locked,
                self.top_k,
                self.hold_buffer_k,
                max_per_sec,
                beta_filter_active,
                &idx_rets,
            );

            let defense_selected = if defense_bps > 0 {
                let def_rows = ctx.factors("defense");
                if def_rows.is_empty() {
                    ctx.warn("[DEFENSE_SLEEVE] defense_idle_share_pct > 0 但 defense 槽位为空");
                    BTreeSet::new()
                } else {
                    let def_ranked = ranked_scores(def_rows);
                    let def_max_per_sec = if self.max_sector_pct >= 100 {
                        self.defense_top_k
                    } else {
                        ((self.defense_top_k * self.max_sector_pct) / 100).max(1)
                    };
                    self.select_sleeve_symbols(
                        ctx,
                        &def_ranked,
                        &held,
                        &locked,
                        self.defense_top_k,
                        self.defense_hold_buffer_k,
                        def_max_per_sec,
                        false,
                        &idx_rets,
                    )
                }
            } else {
                BTreeSet::new()
            };

            let total_avail_bps = (total_target_bps - locked_bps).max(0);
            let offense_avail_bps = if total_target_bps > 0 {
                ((total_avail_bps as i64 * offense_bps as i64) / total_target_bps as i64) as i32
            } else {
                0
            };
            let defense_avail_bps = (total_avail_bps - offense_avail_bps).max(0);

            let offense_adj: Vec<Symbol> = offense_selected.iter().copied().collect();
            let defense_adj: Vec<Symbol> = defense_selected.iter().copied().collect();

            let off_weights = self.compute_target_weights_bps(ctx, &offense_adj, offense_avail_bps);
            let def_weights = self.compute_target_weights_bps(ctx, &defense_adj, defense_avail_bps);

            let mut overlap_cnt = 0_usize;
            let mut combined_weights: BTreeMap<Symbol, i32> = BTreeMap::new();
            for (sym, bps) in off_weights {
                if bps > 0 {
                    *combined_weights.entry(sym).or_insert(0) += bps;
                }
            }
            for (sym, bps) in def_weights {
                if bps > 0 {
                    if combined_weights.contains_key(&sym) {
                        overlap_cnt += 1;
                    }
                    *combined_weights.entry(sym).or_insert(0) += bps;
                }
            }

            self.sum_defense_exp_pct += defense_bps as f64 / 100.0;
            self.sum_defense_cnt += defense_selected.len();
            self.sum_overlap_cnt += overlap_cnt;

            self.execute_target_weights(
                ctx,
                &combined_weights,
                &held,
                &locked,
                &pos_map,
                total_equity,
            )?;
            return Ok(());
        }

        let mut eligible: Vec<(Symbol, BarView)> = Vec::with_capacity(self.hold_buffer_k + 64);
        let mut retained_done = false;
        let mut filled_count = selected.len();

        for sym in ranked {
            if retained_done && filled_count >= self.top_k {
                break;
            }
            let Some(bar) = self.check_base_eligible(ctx, sym) else {
                continue;
            };
            if beta_filter_active {
                match stock_beta_vs_index(ctx, sym, self.beta_lookback, &idx_rets) {
                    Some(b) if b <= self.max_stock_beta => {}
                    _ => {
                        self.beta_rejects += 1;
                        continue;
                    }
                }
            }
            eligible.push((sym, bar));

            if !retained_done && eligible.len() >= self.hold_buffer_k {
                retained_done = true;
                for &(esym, _) in eligible.iter().take(self.hold_buffer_k) {
                    if selected.len() >= self.top_k {
                        break;
                    }
                    if selected.contains(&esym) || !held.contains(&esym) {
                        continue;
                    }
                    let sec = sector_key(ctx, esym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(esym);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                    }
                }
                for &(esym, ebar) in &eligible {
                    if selected.len() >= self.top_k {
                        break;
                    }
                    if selected.contains(&esym) || is_limit_up_locked(&ebar) {
                        continue;
                    }
                    let sec = sector_key(ctx, esym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(esym);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                    }
                }
                filled_count = selected.len();
            } else if retained_done && !selected.contains(&sym) && !is_limit_up_locked(&bar) {
                let sec = sector_key(ctx, sym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(sym);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                    filled_count = selected.len();
                }
            }
        }

        if !retained_done {
            for &(esym, _) in &eligible {
                if selected.len() >= self.top_k {
                    break;
                }
                if selected.contains(&esym) || !held.contains(&esym) {
                    continue;
                }
                let sec = sector_key(ctx, esym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(esym);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                }
            }
            for &(esym, ebar) in &eligible {
                if selected.len() >= self.top_k {
                    break;
                }
                if selected.contains(&esym) || is_limit_up_locked(&ebar) {
                    continue;
                }
                let sec = sector_key(ctx, esym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(esym);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                }
            }
        }

        for &sym in held.difference(&selected) {
            if let Some(pos) = pos_map.get(&sym) {
                let bar = ctx.bar(sym);
                if !is_position_locked(pos, bar.as_ref()) {
                    let keep = keep_locked_qty(pos);
                    ctx.order_target_qty(sym, keep, OrderType::Market)?;
                }
            }
        }

        let adjustable: Vec<Symbol> = selected
            .iter()
            .copied()
            .filter(|s| !locked.contains(s))
            .collect();
        let avail_bps = (target_exp_bps - locked_bps).max(0);
        let weights = self.compute_target_weights_bps(ctx, &adjustable, avail_bps);
        for (sym, bps) in weights {
            if bps <= 0 {
                continue;
            }
            if self.deadband_bps > 0
                && let Some(pos) = pos_map.get(&sym)
            {
                let cur_bps = current_weight_bps(pos, total_equity);
                if (bps - cur_bps).abs() < self.deadband_bps {
                    self.deadband_skips += 1;
                    continue;
                }
            }
            ctx.order_target_weight_bps(sym, bps, OrderType::Market)?;
        }
        Ok(())
    }

    fn on_finish(&mut self, ctx: &mut dyn StrategyContext) -> StrategyResult<()> {
        let avg_exp = if self.rebal_count > 0 {
            self.sum_target_exp_pct / self.rebal_count as f64
        } else {
            0.0
        };
        let avg_def_exp = if self.rebal_count > 0 {
            self.sum_defense_exp_pct / self.rebal_count as f64
        } else {
            0.0
        };
        let avg_def_cnt = if self.rebal_count > 0 {
            self.sum_defense_cnt as f64 / self.rebal_count as f64
        } else {
            0.0
        };
        let avg_overlap = if self.rebal_count > 0 {
            self.sum_overlap_cnt as f64 / self.rebal_count as f64
        } else {
            0.0
        };
        ctx.info(&format!(
            "[RISK_SUMMARY] rebal_days={} avg_target_exp={:.2}% min_target_exp={:.2}% avg_def_exp={:.2}% avg_def_cnt={:.1} avg_overlap={:.1} def_gate_cuts={} vol_cut_days={} trend_def_days={} own_eq_def_days={} beta_rejects={} overlay_scales={} tiers=[{},{},{},{}] db_skips={}",
            self.rebal_count,
            avg_exp,
            self.min_target_exp_pct,
            avg_def_exp,
            avg_def_cnt,
            avg_overlap,
            self.def_gate_cut_days,
            self.vol_cut_days,
            self.defensive_days,
            self.own_eq_def_days,
            self.beta_rejects,
            self.overlay_scale_days,
            self.tier_counts[0],
            self.tier_counts[1],
            self.tier_counts[2],
            self.tier_counts[3],
            self.deadband_skips
        ));
        Ok(())
    }
}

#[cfg(not(test))]
qsuite_strategy_sdk::export_strategy!(CustomStrategy);
