use qsuite_strategy_sdk::*;
use std::collections::{BTreeMap, BTreeSet};

const AMOUNT_WAN_SCALE: f64 = 10_000.0;
const CAP_YI_SCALE: f64 = 100_000_000.0;
const HIST_AMOUNT_LOOKBACK: usize = 20;
const HIST_AMOUNT_MIN_VALID: usize = 10;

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
}

impl Strategy for CustomStrategy {
    fn metadata(&self) -> StrategyMeta {
        StrategyMeta {
            name: "mf5d_rebalance".into(),
            version: "1.0.0".into(),
            description: "Study 5 多因子5日换仓 R1 等权定期调仓策略（abi-v3）".into(),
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
        {
            return Err("调仓参数超出范围".into());
        }
        Ok(())
    }

    fn on_bar_close(&mut self, ctx: &mut dyn StrategyContext) -> StrategyResult<()> {
        if !ctx.trade_day_index().is_multiple_of(self.rebalance_days) {
            return Ok(());
        }

        let account = ctx.account();
        let total_equity = if account.total_equity.is_none() {
            0.0
        } else {
            account.total_equity.to_f64()
        };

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
        let ranked = ranked_scores(ctx.factors("signal"));

        // Lazily check base eligibility along ranked order:
        // keep collecting past hold_buffer_k only if we still haven't filled top_k under sector caps.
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
            eligible.push((sym, bar));

            // Once we have hold_buffer_k base-eligible stocks, run Pass 1 (buffer retention).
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
                // Now immediately run Pass 2 over already-collected eligible stocks.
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
            } else if retained_done {
                if !selected.contains(&sym) && !is_limit_up_locked(&bar) {
                    let sec = sector_key(ctx, sym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(sym);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                        filled_count = selected.len();
                    }
                }
            }
        }

        // If total eligible universe is smaller than hold_buffer_k, finish Pass 1 + Pass 2 over it.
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

        // Sell held symbols not in selected (respecting locked unsellable shares).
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
        if !adjustable.is_empty() {
            let avail_bps = (self.max_total_weight_bps - locked_bps).max(0);
            let per_bps = avail_bps / adjustable.len() as i32;
            if per_bps > 0 {
                for sym in adjustable {
                    ctx.order_target_weight_bps(sym, per_bps, OrderType::Market)?;
                }
            }
        }
        Ok(())
    }
}

#[cfg(not(test))]
qsuite_strategy_sdk::export_strategy!(CustomStrategy);
