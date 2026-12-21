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
    max_bps: i128,
    min_list_days: i32,
    min_avg_amount_wan: f64,
    min_circ_cap_yi: f64,
    min_price_yuan: f64,
    exclude_star: bool,
    exclude_chinext: bool,
    max_sector_pct: usize,
    buckets: Vec<BTreeMap<Symbol, i64>>,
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

fn tradable(bar: BarView, side: Side) -> bool {
    let price = bar.open.raw();
    bar.trade_status == TradeStatus::Trading
        && price > 0
        && (!bar.has_price_limit
            || match side {
                Side::Buy => price < bar.limit_up.raw(),
                Side::Sell => price > bar.limit_down.raw(),
            })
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

impl CustomStrategy {
    fn max_per_sector(&self) -> usize {
        if self.max_sector_pct >= 100 {
            self.top_k
        } else {
            ((self.top_k * self.max_sector_pct) / 100).max(1)
        }
    }

    // Zero-lookahead eligibility at open using T-1 pre_close, circulating_shares, and past 20d avg amount.
    fn check_base_eligible(&self, ctx: &dyn StrategyContext, sym: Symbol) -> Option<BarView> {
        let info = ctx.security_info(sym)?;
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

        let bar = ctx.bar(sym)?;
        if bar.trade_status != TradeStatus::Trading || bar.risk_status != RiskStatus::Normal {
            return None;
        }
        if bar.open.is_none() || bar.open.raw() <= 0 {
            return None;
        }
        if bar.has_price_limit && !bar.limit_down.is_none() && bar.open.raw() <= bar.limit_down.raw() {
            return None;
        }
        if bar.pre_close.is_none() || bar.pre_close.raw() <= 0 {
            return None;
        }
        let pre_close = bar.pre_close.to_f64();
        if self.min_price_yuan > 0.0 && pre_close < self.min_price_yuan {
            return None;
        }
        if self.min_circ_cap_yi > 0.0 {
            let sc = ctx.share_capital(sym)?;
            if sc.circulating_shares.is_none() || sc.circulating_shares.raw() <= 0 {
                return None;
            }
            let circ_cap = sc.circulating_shares.to_f64() * pre_close;
            if circ_cap < self.min_circ_cap_yi * CAP_YI_SCALE {
                return None;
            }
        }
        if self.min_avg_amount_wan > 0.0 {
            let avg_amt = avg_amount_raw(ctx, sym)?;
            if avg_amt < self.min_avg_amount_wan * AMOUNT_WAN_SCALE {
                return None;
            }
        }
        Some(bar)
    }

    // 只在盘前/开盘权益到账后重分配送转股。按累计比例取整，同一证券各桶之和严格等于实股。
    fn reconcile(&mut self, ctx: &dyn StrategyContext) -> StrategyResult<()> {
        for bucket in &mut self.buckets {
            bucket.retain(|&symbol, qty| *qty > 0 && ctx.position(symbol).is_some());
        }
        for p in ctx.positions() {
            let sum: i128 = self
                .buckets
                .iter()
                .filter_map(|bucket| bucket.get(&p.symbol))
                .map(|&qty| i128::from(qty))
                .sum();
            let actual = i128::from(p.total_qty.raw());
            if sum == actual {
                continue;
            }
            if sum == 0 {
                return Err("无法将未知持仓分配至子桶".into());
            }
            let (mut prefix, mut allocated) = (0, 0);
            for bucket in &mut self.buckets {
                if let Some(qty) = bucket.get_mut(&p.symbol) {
                    prefix += i128::from(*qty);
                    let end = prefix * actual / sum;
                    *qty = (end - allocated) as i64;
                    allocated = end;
                }
            }
        }
        Ok(())
    }
}

impl Strategy for CustomStrategy {
    fn metadata(&self) -> StrategyMeta {
        StrategyMeta {
            name: "mf5d_staggered".into(),
            version: "1.0.0".into(),
            description: "Study 5 多因子5日换仓 R3c 分桶滚动调仓策略（abi-v3）".into(),
        }
    }

    fn init(
        &mut self,
        _ctx: &mut dyn StrategyContext,
        params: &BTreeMap<String, String>,
    ) -> StrategyResult<()> {
        self.top_k = parse_param(params, "top_k", "30")?;
        self.hold_buffer_k = parse_param(params, "hold_buffer_k", "75")?;
        let days: usize = parse_param(params, "rebalance_days", "5")?;
        let max_bps_i32: i32 = parse_param(params, "max_total_weight_bps", "9500")?;
        self.max_bps = i128::from(max_bps_i32);
        self.min_list_days = parse_param(params, "min_list_days", "60")?;
        self.min_avg_amount_wan = parse_param(params, "min_avg_amount_wan", "3000")?;
        self.min_circ_cap_yi = parse_param(params, "min_circ_cap_yi", "20")?;
        self.min_price_yuan = parse_param(params, "min_price_yuan", "2.0")?;
        self.exclude_star = parse_bool_flag(params, "exclude_star", "1")?;
        self.exclude_chinext = parse_bool_flag(params, "exclude_chinext", "0")?;
        self.max_sector_pct = parse_param(params, "max_sector_pct", "20")?;

        if self.top_k == 0
            || self.hold_buffer_k < self.top_k
            || !(1..=252).contains(&days)
            || !(0..=10_000).contains(&max_bps_i32)
            || self.min_list_days < 0
            || !(1..=100).contains(&self.max_sector_pct)
            || !self.min_avg_amount_wan.is_finite()
            || self.min_avg_amount_wan < 0.0
            || !self.min_circ_cap_yi.is_finite()
            || self.min_circ_cap_yi < 0.0
            || !self.min_price_yuan.is_finite()
            || self.min_price_yuan < 0.0
        {
            return Err("分桶调仓参数超出范围".into());
        }
        self.buckets = vec![BTreeMap::new(); days];
        Ok(())
    }

    fn on_bar_open(&mut self, ctx: &mut dyn StrategyContext) -> StrategyResult<()> {
        let Some(day) = ctx.trade_day_index().checked_sub(1) else {
            return Ok(());
        };
        self.reconcile(ctx)?;
        let due_idx = day % self.buckets.len();
        let due = self.buckets[due_idx].clone();
        let account = ctx.account();
        let cash = i128::from(account.available_cash.raw());
        let mut held = 0i128;
        let mut other = 0i128;
        let mut locked = 0i128;
        let mut sellable = BTreeMap::new();
        let mut locked_syms: BTreeSet<Symbol> = BTreeSet::new();
        let mut sector_counts: BTreeMap<String, usize> = BTreeMap::new();
        let held_in_due: BTreeSet<Symbol> = due
            .iter()
            .filter(|(_, qty)| **qty > 0)
            .map(|(sym, _)| *sym)
            .collect();

        for p in ctx.positions() {
            let sym = p.symbol;
            let qty = due.get(&sym).copied().unwrap_or(0);
            let bar = ctx.bar(sym);
            let price = i128::from(
                bar.filter(|b| b.open.raw() > 0)
                    .map_or(p.last_price.raw(), |b| b.open.raw()),
            );
            if price <= 0 {
                return Err("持仓缺少有效估值".into());
            }
            held += price * i128::from(p.total_qty.raw());
            other += price * i128::from(p.total_qty.raw() - qty);
            let allowed = if bar.is_some_and(|b| tradable(b, Side::Sell)) {
                qty.min(p.sellable_qty.raw())
            } else {
                0
            };
            if qty > allowed {
                locked += price * i128::from(qty - allowed);
                locked_syms.insert(sym);
                let sec = sector_key(ctx, sym);
                *sector_counts.entry(sec).or_insert(0) += 1;
            }
            if allowed > 0 {
                sellable.insert(sym, (allowed, price));
            }
        }

        let target = (held + cash + i128::from(account.frozen_cash.raw())) * self.max_bps / 10000;
        let budget = ((target / self.buckets.len() as i128).min(target - other) - locked).max(0);

        let mut scores: Vec<_> = ctx
            .factors("signal")
            .iter()
            .filter(|f| f.value.is_finite())
            .collect();
        scores.sort_by(|a, b| b.value.total_cmp(&a.value).then(a.symbol.cmp(&b.symbol)));

        let max_per_sec = self.max_per_sector();
        let mut selected: BTreeSet<Symbol> = locked_syms.clone();
        let mut selected_bars: BTreeMap<Symbol, BarView> = BTreeMap::new();
        let mut eligible: Vec<(Symbol, BarView)> = Vec::with_capacity(self.hold_buffer_k + 64);
        let mut retained_done = false;
        let mut filled_count = selected.len();

        for f in scores {
            if retained_done && filled_count >= self.top_k {
                break;
            }
            let sym = f.symbol;
            let Some(bar) = self.check_base_eligible(ctx, sym) else {
                continue;
            };
            eligible.push((sym, bar));

            if !retained_done && eligible.len() >= self.hold_buffer_k {
                retained_done = true;
                for &(esym, ebar) in eligible.iter().take(self.hold_buffer_k) {
                    if selected.len() >= self.top_k {
                        break;
                    }
                    if selected.contains(&esym) || !held_in_due.contains(&esym) {
                        continue;
                    }
                    let sec = sector_key(ctx, esym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(esym);
                        selected_bars.insert(esym, ebar);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                    }
                }
                for &(esym, ebar) in &eligible {
                    if selected.len() >= self.top_k {
                        break;
                    }
                    if selected.contains(&esym) || !tradable(ebar, Side::Buy) {
                        continue;
                    }
                    let sec = sector_key(ctx, esym);
                    let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                    if cnt < max_per_sec {
                        selected.insert(esym);
                        selected_bars.insert(esym, ebar);
                        *sector_counts.entry(sec).or_insert(0) += 1;
                    }
                }
                filled_count = selected.len();
            } else if retained_done && !selected.contains(&sym) && tradable(bar, Side::Buy) {
                let sec = sector_key(ctx, sym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(sym);
                    selected_bars.insert(sym, bar);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                    filled_count = selected.len();
                }
            }
        }

        if !retained_done {
            for &(esym, ebar) in &eligible {
                if selected.len() >= self.top_k {
                    break;
                }
                if selected.contains(&esym) || !held_in_due.contains(&esym) {
                    continue;
                }
                let sec = sector_key(ctx, esym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(esym);
                    selected_bars.insert(esym, ebar);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                }
            }
            for &(esym, ebar) in &eligible {
                if selected.len() >= self.top_k {
                    break;
                }
                if selected.contains(&esym) || !tradable(ebar, Side::Buy) {
                    continue;
                }
                let sec = sector_key(ctx, esym);
                let cnt = sector_counts.get(&sec).copied().unwrap_or(0);
                if cnt < max_per_sec {
                    selected.insert(esym);
                    selected_bars.insert(esym, ebar);
                    *sector_counts.entry(sec).or_insert(0) += 1;
                }
            }
        }

        let adjustable: Vec<(Symbol, BarView)> = selected
            .into_iter()
            .filter(|sym| !locked_syms.contains(sym))
            .filter_map(|sym| selected_bars.get(&sym).copied().map(|bar| (sym, bar)))
            .collect();

        let per = budget / adjustable.len().max(1) as i128;
        let mut buys = Vec::new();
        let mut retained = 0i128;
        for (sym, bar) in adjustable {
            let price = i128::from(bar.open.raw());
            let desired = (per / price) as i64;
            let keep = if let Some((qty, _)) = sellable.get_mut(&sym) {
                let kept = desired.min(*qty);
                *qty -= kept;
                kept
            } else {
                0
            };
            retained += price * i128::from(keep);
            if desired > keep && tradable(bar, Side::Buy) {
                buys.push((sym, desired - keep, price));
            }
        }

        let mut proceeds = 0i128;
        for (sym, (qty, price)) in sellable {
            if qty <= 0 {
                continue;
            }
            let pos = ctx.position(sym).ok_or("缺少实股")?;
            let step = ctx
                .security_info(sym)
                .ok_or("缺少交易单位")?
                .order_qty_step
                .raw()
                .max(1);
            let sale = if qty == pos.sellable_qty.raw() {
                qty
            } else {
                qty / step * step
            };
            retained += price * i128::from(qty - sale);
            if sale > 0 {
                ctx.submit_order(&OrderRequest::new(
                    sym,
                    Side::Sell,
                    Qty::shares(sale),
                    OrderType::Market,
                ))?;
                proceeds += price * i128::from(sale);
            }
        }

        let mut remaining = (budget - retained).min(cash + proceeds).max(0);
        for (sym, qty, price) in buys {
            let info = ctx.security_info(sym).ok_or("缺少交易单位")?;
            let buy = round_buy_qty(
                Qty::shares(qty.min((remaining / price) as i64)),
                info.min_order_qty,
                info.order_qty_step,
            );
            if buy.raw() > 0 {
                ctx.submit_order(&OrderRequest::new(sym, Side::Buy, buy, OrderType::Market))?;
                remaining -= price * i128::from(buy.raw());
            }
        }
        Ok(())
    }

    fn on_bar_close(&mut self, ctx: &mut dyn StrategyContext) -> StrategyResult<()> {
        let Some(day) = ctx.trade_day_index().checked_sub(1) else {
            return Ok(());
        };
        let idx = day % self.buckets.len();
        for fill in ctx.today_fills() {
            let qty = self.buckets[idx].entry(fill.symbol).or_default();
            let fill_qty = fill.qty.raw();
            match fill.side {
                Side::Buy => *qty += fill_qty,
                Side::Sell if *qty >= fill_qty => *qty -= fill_qty,
                Side::Sell => return Err("卖出超过子桶持仓".into()),
            }
        }
        Ok(())
    }
}

#[cfg(not(test))]
qsuite_strategy_sdk::export_strategy!(CustomStrategy);
