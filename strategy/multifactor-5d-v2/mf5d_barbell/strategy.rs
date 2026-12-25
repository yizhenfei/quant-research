use qsuite_strategy_sdk::*;
use std::collections::BTreeMap;

const ONE_YI: i64 = 100_000_000;
const ONE_WAN: i64 = 10_000;
const MIN_TRANSFER_YUAN: i64 = 100_000;
const BPS_DENOM_I128: i128 = 10_000;
const FUT_MARGIN_RATE: f64 = 0.12;
const FUT_MAX_MARGIN_USE: f64 = 0.70;

#[derive(StrategyParams, Clone)]
struct Params {
    #[param(default = 4500, range = 0..=9500, desc = "高弹性Alpha股票腿权重(bps，占股票子账户)")]
    alpha_weight_bps: i32,
    #[param(default = 3000, range = 0..=9500, desc = "高股息低波防御股票腿权重(bps，占股票子账户)")]
    def_weight_bps: i32,
    #[param(default = 0, range = 0..=8000, desc = "10年国债ETF(511260.SH)权重(bps，占股票子账户)")]
    bond_etf_bps: i32,
    #[param(default = 2000, range = 0..=5000, desc = "黄金ETF(518880.SH)权重(bps，占股票子账户)")]
    gold_etf_bps: i32,
    #[param(default = 9500, range = 1000..=9800, desc = "股票子账户目标仓位上限(bps)")]
    max_stock_util_bps: i32,
    #[param(default = 35, range = 5..=150, desc = "Alpha腿目标持仓数")]
    alpha_top_k: usize,
    #[param(default = 55, range = 5..=250, desc = "Alpha腿缓冲带上限")]
    alpha_hold_k: usize,
    #[param(default = 25, range = 5..=150, desc = "防御腿目标持仓数")]
    def_top_k: usize,
    #[param(default = 40, range = 5..=250, desc = "防御腿缓冲带上限")]
    def_hold_k: usize,
    #[param(default = 5, range = 1..=20, desc = "错峰滚动批次数")]
    tranches: usize,
    #[param(default = 16, range = 1..=100, desc = "Alpha腿单行业最大权重(%)")]
    alpha_max_sector_pct: usize,
    #[param(default = 40, range = 1..=100, desc = "防御腿单行业最大权重(%)")]
    def_max_sector_pct: usize,
    #[param(default = 20, range = 0..=500, desc = "Alpha腿最小流通市值(亿)")]
    alpha_min_cap_yi: i64,
    #[param(default = 3000, range = 0..=50000, desc = "Alpha腿20日均成交额门槛(万)")]
    alpha_min_amt_wan: i64,
    #[param(default = 50, range = 0..=1000, desc = "防御腿最小流通市值(亿)")]
    def_min_cap_yi: i64,
    #[param(default = 5000, range = 0..=50000, desc = "防御腿20日均成交额门槛(万)")]
    def_min_amt_wan: i64,
    #[param(default = 20, range = 0..=50, desc = "股票相对调仓死区(%)")]
    deadband_pct: u32,
    #[param(default = 0, range = 0..=25000, desc = "国债期货T多头目标名义权重(bps，占总权益)")]
    treasury_long_bps: i32,
    #[param(default = "NONE", choices = ["NONE", "STATIC", "TREND_BASIS"], desc = "仅对Alpha腿的对冲触发模式")]
    alpha_hedge_mode: String,
    #[param(default = "IM_OR_IC", choices = ["IC", "IM", "IM_OR_IC"], desc = "Alpha腿对冲股指期货品种")]
    alpha_hedge_product: String,
    #[param(default = 10000, range = 0..=15000, desc = "Alpha腿对冲比例(bps，仅作用于Alpha腿)")]
    alpha_hedge_ratio_bps: i32,
    #[param(default = 8, range = 1..=30, desc = "TREND_BASIS模式下年化贴水容忍上限(%)")]
    basis_cap_pct: usize,
    #[param(default = true, desc = "是否按Alpha腿持仓滚动Beta缩放对冲手数")]
    use_beta_scaling: bool,
    #[param(default = 60, range = 20..=120, desc = "滚动Beta估计窗口(交易日)")]
    beta_window: usize,
    #[param(default = 8, range = 0..=50, desc = "期货目标手数死区(%)")]
    hedge_deadband_pct: usize,
    #[param(default = 3000, range = 500..=5000, desc = "期货子账户目标权益占比(bps)")]
    fut_target_share_bps: i32,
    #[param(default = 2400, range = 500..=4500, desc = "期货子账户最低权益占比触发补水(bps)")]
    fut_min_share_bps: i32,
    #[param(default = 3600, range = 1000..=6000, desc = "期货子账户最高权益占比触发回流(bps)")]
    fut_max_share_bps: i32,
}

#[derive(Default)]
struct Mf5dBarbell {
    params: Params,
    alpha_book: Option<StaggeredWeightBook>,
    def_book: Option<StaggeredWeightBook>,
    rebal_days: usize,
    sum_alpha_tot_pct: f64,
    sum_def_tot_pct: f64,
    sum_etf_tot_pct: f64,
    sum_t_tot_pct: f64,
    sum_short_tot_pct: f64,
    sum_gross_tot_pct: f64,
    sum_held_stocks: f64,
    bond_days: usize,
    gold_days: usize,
    hedge_days: usize,
    in_bear_regime: bool,
    dyn_full_days: usize,
    dyn_half_days: usize,
    dyn_off_days: usize,
    rolls: usize,
    t_days: usize,
    t_rolls: usize,
    last_fut_lots: i64,
    last_t_lots: i64,
    sum_beta: f64,
    beta_days: usize,
    sum_fut_margin_ratio: f64,
    max_fut_margin_ratio: f64,
    fut_margin_days: usize,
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
        Some((b_sum / w_sum).clamp(0.5, 1.5))
    } else {
        None
    }
}

impl Strategy for Mf5dBarbell {
    type Params = Params;

    fn metadata(&self) -> StrategyMeta {
        StrategyMeta {
            name: "mf5d_barbell".into(),
            version: "2.0.0".into(),
            description: "双因子哑铃 + 黄金ETF + 国债期货T风险平价叠加 + Alpha腿熊市对冲（ABI v5）".into(),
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
        if !has_alpha && !has_def {
            return Ok(());
        }

        let has_fut_sub = (self.params.treasury_long_bps > 0
            || self.params.alpha_hedge_mode != "NONE")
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
                let min_free_cash = (margin_used as i128 * 45 / 100) as i64;
                let transferable_raw = excess_raw.min(fut_avail.saturating_sub(min_free_cash)).max(0);
                if transferable_raw >= min_transfer.raw() {
                    let amt = Money::from_raw(transferable_raw, total_eq.currency, total_eq.scale);
                    if ctx.transfer_cash(1, 0, amt).is_ok() {
                        self.transfers_to_stock += 1;
                    }
                }
            }
        }

        // 2. Stock + ETF SubPortfolio 0 (PR #212: ThreePassExecutor scales against subportfolios()[0].total_equity).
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

        let mut etf_weights: BTreeMap<Symbol, i32> = BTreeMap::new();
        if self.params.bond_etf_bps > 0 {
            let sym = Symbol::from_str("511260.SH");
            if ctx.bar(sym).is_some() {
                etf_weights.insert(sym, self.params.bond_etf_bps);
                self.bond_days += 1;
            }
        }
        if self.params.gold_etf_bps > 0 {
            let sym = Symbol::from_str("518880.SH");
            if ctx.bar(sym).is_some() {
                etf_weights.insert(sym, self.params.gold_etf_bps);
                self.gold_days += 1;
            }
        }
        let etf_sum_bps: i32 = etf_weights.values().copied().sum();

        let eq_avail_bps = (stock_budget_bps - etf_sum_bps - locked_sub_bps).max(0);
        let req_alpha = self.params.alpha_weight_bps.max(0);
        let req_def = self.params.def_weight_bps.max(0);
        let req_sum = req_alpha.saturating_add(req_def);
        let (alpha_bps, def_bps) = if req_sum <= eq_avail_bps || req_sum == 0 {
            (req_alpha, req_def)
        } else {
            let a = ((i64::from(req_alpha) * i64::from(eq_avail_bps)) / i64::from(req_sum)) as i32;
            let d = (eq_avail_bps - a).max(0);
            (a, d)
        };

        let allocator = WeightAllocator::InvVol(InvVolConfig::default());
        let mut alpha_targets: BTreeMap<Symbol, i32> = BTreeMap::new();
        let mut def_targets: BTreeMap<Symbol, i32> = BTreeMap::new();

        if alpha_bps > 0 && has_alpha {
            let ranked = ranked_factor_symbols(ctx.factors("alpha"));
            let filter = build_filter(self.params.alpha_min_cap_yi, self.params.alpha_min_amt_wan);
            let sel_cfg = TopKBufferConfig::new(
                self.params.alpha_top_k,
                self.params.alpha_hold_k,
                self.params.alpha_max_sector_pct,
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
            let slot_w = allocator.allocate_bps(ctx, &sel.selected, alpha_bps)?;
            let book = self.alpha_book.as_mut().unwrap();
            book.push_tranche(slot_w)?;
            for (sym, w) in book.target_weights_bps() {
                if w > 0 {
                    *alpha_targets.entry(sym).or_insert(0) += w;
                }
            }
        }

        if def_bps > 0 && has_def {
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
            let slot_w = allocator.allocate_bps(ctx, &sel.selected, def_bps)?;
            let book = self.def_book.as_mut().unwrap();
            book.push_tranche(slot_w)?;
            for (sym, w) in book.target_weights_bps() {
                if w > 0 {
                    *def_targets.entry(sym).or_insert(0) += w;
                }
            }
        }

        let alpha_target_sum_bps: i32 = alpha_targets.values().copied().sum();
        let def_target_sum_bps: i32 = def_targets.values().copied().sum();

        let mut merged_stocks: BTreeMap<Symbol, i32> = BTreeMap::new();
        for (&sym, &w) in &alpha_targets {
            *merged_stocks.entry(sym).or_insert(0) += w;
        }
        for (&sym, &w) in &def_targets {
            *merged_stocks.entry(sym).or_insert(0) += w;
        }

        // Remove locked symbols from target map since execute_with_etf adds locked_sub_bps back.
        for sym in &locked.locked {
            merged_stocks.remove(sym);
        }
        let stock_sum: i32 = merged_stocks.values().copied().sum();
        let max_stock_sum = (stock_budget_bps - etf_sum_bps - locked_sub_bps).max(0);
        if stock_sum > max_stock_sum && stock_sum > 0 {
            for w in merged_stocks.values_mut() {
                *w = ((i64::from(*w) * i64::from(max_stock_sum)) / i64::from(stock_sum)) as i32;
            }
        }

        let mut executor = ThreePassExecutor::new()
            .with_stock_deadband(Deadband::RelativePct(self.params.deadband_pct as u16))
            .with_skip_deadband_on_entry(true)
            .with_max_total_weight_bps(stock_budget_bps)
            .with_cost_buffer_bps(80);
        if etf_weights.is_empty() {
            executor.execute(ctx, &merged_stocks)?;
        } else {
            executor = executor.with_etf_deadband(Deadband::Bps(100));
            executor.execute_with_etf(ctx, &merged_stocks, &etf_weights, locked_sub_bps)?;
        }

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

        // 3. Alpha-Only Index Futures Bear Hedge (SubPortfolio 1, PositionSide::Short).
        let mut eq_short_margin = 0.0_f64;
        let mut actual_short_notional = 0.0_f64;
        if has_fut_sub
            && self.params.alpha_hedge_mode != "NONE"
            && self.params.alpha_hedge_ratio_bps > 0
            && !alpha_targets.is_empty()
        {
            let (dom_opt, idx_sym) = match self.params.alpha_hedge_product.as_str() {
                "IM" => (ctx.dominant_future(FutureProduct::Im), "000852.SH"),
                "IM_OR_IC" => {
                    if let Some(d) = ctx.dominant_future(FutureProduct::Im) {
                        (Some(d), "000852.SH")
                    } else {
                        (ctx.dominant_future(FutureProduct::Ic), "000905.SH")
                    }
                }
                _ => (ctx.dominant_future(FutureProduct::Ic), "000905.SH"),
            };
            let today = ctx.current_date();
            let mut to_close: Vec<Symbol> = Vec::new();
            for p in ctx.future_positions(1) {
                if p.side == PositionSide::Short && p.total_qty.is_positive() {
                    let expiring = ctx
                        .future_info(p.symbol)
                        .is_some_and(|info| today >= info.delist_date);
                    let non_dom = dom_opt.is_some_and(|d| d != p.symbol);
                    if expiring || non_dom {
                        to_close.push(p.symbol);
                    }
                }
            }
            let mut rolled_today = false;
            for sym in to_close {
                let _ = ctx.order_future_target_lots(
                    1,
                    sym,
                    PositionSide::Short,
                    0,
                    OrderType::Market,
                );
                rolled_today = true;
                self.rolls += 1;
            }

            if let Some(dom) = dom_opt {
                if let (Some(info), Some(fbar)) = (ctx.future_info(dom), ctx.future_bar(dom)) {
                    let px_opt = fbar.open_opt().or_else(|| fbar.pre_settle_opt());
                    if let Some(px) = px_opt {
                        let px_f64 = px.to_f64();
                        let contract_notional = px_f64 * f64::from(info.multiplier);
                        let fut_eq_f64 = ctx.subportfolios()[1].total_equity.to_f64();
                        if contract_notional > 0.0 && total_eq_f64 > 0.0 && fut_eq_f64 > 0.0 {
                            let eff_hedge_ratio_bps =
                                if self.params.alpha_hedge_mode == "TREND_BASIS" {
                                    let idx_hist = ctx.index_history(Symbol::from_str(idx_sym), 60);
                                    if idx_hist.len() >= 20 {
                                        let closes: Vec<f64> = idx_hist
                                            .iter()
                                            .filter_map(|b| {
                                                (!b.close.is_none()).then(|| b.close.to_f64())
                                            })
                                            .collect();
                                        if closes.len() >= 20 {
                                            let idx_close = *closes.last().unwrap_or(&0.0);
                                            let ma60 =
                                                closes.iter().sum::<f64>() / (closes.len() as f64);
                                            if idx_close > 0.0 && ma60 > 0.0 {
                                                if idx_close < 0.99 * ma60 {
                                                    self.in_bear_regime = true;
                                                } else if idx_close > 1.01 * ma60 {
                                                    self.in_bear_regime = false;
                                                }
                                                if !self.in_bear_regime {
                                                    self.dyn_off_days += 1;
                                                    0
                                                } else {
                                                    let pre_s = fbar
                                                        .pre_settle_opt()
                                                        .map(|v| v.to_f64())
                                                        .unwrap_or(px_f64);
                                                    let dte = days_between(today, info.delist_date)
                                                        .max(10)
                                                        as f64;
                                                    let ann_basis =
                                                        (pre_s / idx_close - 1.0) * (365.0 / dte);
                                                    let limit =
                                                        -(self.params.basis_cap_pct as f64 / 100.0);
                                                    if ann_basis >= limit {
                                                        self.dyn_full_days += 1;
                                                        self.params.alpha_hedge_ratio_bps
                                                    } else {
                                                        self.dyn_half_days += 1;
                                                        self.params.alpha_hedge_ratio_bps / 2
                                                    }
                                                }
                                            } else {
                                                self.dyn_off_days += 1;
                                                0
                                            }
                                        } else {
                                            self.dyn_off_days += 1;
                                            0
                                        }
                                    } else {
                                        self.dyn_off_days += 1;
                                        0
                                    }
                                } else {
                                    self.params.alpha_hedge_ratio_bps
                                };

                            let port_beta =
                                if eff_hedge_ratio_bps > 0 && self.params.use_beta_scaling {
                                    match estimate_portfolio_beta(
                                        ctx,
                                        &alpha_targets,
                                        self.params.beta_window,
                                        idx_sym,
                                    ) {
                                        Some(b) => {
                                            self.sum_beta += b;
                                            self.beta_days += 1;
                                            b
                                        }
                                        None => 1.0,
                                    }
                                } else {
                                    1.0
                                };

                            let alpha_notional = stock_sub_eq_f64
                                * (f64::from(alpha_target_sum_bps) / 10_000.0);
                            let target_lots = if eff_hedge_ratio_bps == 0 {
                                0
                            } else {
                                let target_short_notional = alpha_notional
                                    * port_beta
                                    * (f64::from(eff_hedge_ratio_bps) / 10_000.0);
                                let raw_lots =
                                    (target_short_notional / contract_notional).round() as i64;
                                let max_safe_lots = ((fut_eq_f64 * FUT_MAX_MARGIN_USE)
                                    / (contract_notional * FUT_MARGIN_RATE))
                                    .floor() as i64;
                                raw_lots.clamp(0, max_safe_lots.max(0))
                            };

                            let cur_lots = ctx
                                .future_position(1, dom, PositionSide::Short)
                                .map_or(0, |p| p.total_qty.to_whole_shares().unwrap_or(0));
                            let deadband_lots = ((target_lots.unsigned_abs() as usize
                                * self.params.hedge_deadband_pct
                                + 50)
                                / 100)
                                .max(1) as i64;

                            if (target_lots == 0 && cur_lots > 0)
                                || (target_lots > 0
                                    && (rolled_today
                                        || cur_lots == 0
                                        || (target_lots - cur_lots).abs() >= deadband_lots))
                            {
                                let _ = ctx.order_future_target_lots(
                                    1,
                                    dom,
                                    PositionSide::Short,
                                    target_lots,
                                    OrderType::Market,
                                );
                                self.last_fut_lots = target_lots;
                            } else {
                                self.last_fut_lots = cur_lots;
                            }

                            actual_short_notional = (self.last_fut_lots as f64) * contract_notional;
                            eq_short_margin = actual_short_notional * FUT_MARGIN_RATE;
                            self.hedge_days += 1;
                        }
                    }
                }
            }
        }

        // 4. CFFEX T 10Y Treasury Futures Long (SubPortfolio 1, PositionSide::Long).
        let mut actual_t_notional = 0.0_f64;
        let mut actual_t_margin = 0.0_f64;
        if has_fut_sub && self.params.treasury_long_bps > 0 {
            let today = ctx.current_date();
            let t_dom_opt = ctx.dominant_future(FutureProduct::T);
            let mut t_to_close: Vec<Symbol> = Vec::new();
            for p in ctx.future_positions(1) {
                if p.side == PositionSide::Long && p.total_qty.is_positive() {
                    let expiring = ctx
                        .future_info(p.symbol)
                        .is_some_and(|info| today >= info.delist_date);
                    let non_dom = t_dom_opt.is_some_and(|d| d != p.symbol);
                    if expiring || non_dom {
                        t_to_close.push(p.symbol);
                    }
                }
            }
            let mut t_rolled = false;
            for sym in t_to_close {
                let _ = ctx.order_future_target_lots(
                    1,
                    sym,
                    PositionSide::Long,
                    0,
                    OrderType::Market,
                );
                t_rolled = true;
                self.t_rolls += 1;
            }
            if let Some(t_dom) = t_dom_opt {
                if let (Some(info), Some(tbar)) = (ctx.future_info(t_dom), ctx.future_bar(t_dom)) {
                    if let Some(px) = tbar.open_opt().or_else(|| tbar.pre_settle_opt()) {
                        let px_f64 = px.to_f64();
                        let t_notional = px_f64 * f64::from(info.multiplier);
                        let fut_eq_f64 = ctx.subportfolios()[1].total_equity.to_f64();
                        if t_notional > 0.0 && fut_eq_f64 > 0.0 && total_eq_f64 > 0.0 {
                            let target_t_notional = total_eq_f64
                                * (f64::from(self.params.treasury_long_bps) / 10_000.0);
                            let raw_t_lots = (target_t_notional / t_notional).round() as i64;
                            let rem_margin =
                                (fut_eq_f64 * FUT_MAX_MARGIN_USE - eq_short_margin).max(0.0);
                            let max_t_lots =
                                (rem_margin / (t_notional * FUT_MARGIN_RATE)).floor() as i64;
                            let target_t_lots = raw_t_lots.clamp(0, max_t_lots.max(0));
                            let cur_t_lots = ctx
                                .future_position(1, t_dom, PositionSide::Long)
                                .map_or(0, |p| p.total_qty.to_whole_shares().unwrap_or(0));
                            let db_t = ((target_t_lots.unsigned_abs() as usize
                                * self.params.hedge_deadband_pct
                                + 50)
                                / 100)
                                .max(1) as i64;
                            if (target_t_lots == 0 && cur_t_lots > 0)
                                || (target_t_lots > 0
                                    && (t_rolled
                                        || cur_t_lots == 0
                                        || (target_t_lots - cur_t_lots).abs() >= db_t))
                            {
                                let _ = ctx.order_future_target_lots(
                                    1,
                                    t_dom,
                                    PositionSide::Long,
                                    target_t_lots,
                                    OrderType::Market,
                                );
                                self.last_t_lots = target_t_lots;
                            } else {
                                self.last_t_lots = cur_t_lots;
                            }
                            actual_t_notional = (self.last_t_lots as f64) * t_notional;
                            actual_t_margin = actual_t_notional * FUT_MARGIN_RATE;
                            if self.last_t_lots > 0 {
                                self.t_days += 1;
                            }
                        }
                    }
                }
            }
        }

        if has_fut_sub {
            let fut_eq_f64 = ctx.subportfolios()[1].total_equity.to_f64();
            if fut_eq_f64 > 0.0 {
                let comb_margin = (eq_short_margin + actual_t_margin) / fut_eq_f64;
                self.sum_fut_margin_ratio += comb_margin;
                if comb_margin > self.max_fut_margin_ratio {
                    self.max_fut_margin_ratio = comb_margin;
                }
                self.fut_margin_days += 1;
            }
        }

        let alpha_tot_pct = sub_share_f64 * (f64::from(alpha_target_sum_bps) / 100.0);
        let def_tot_pct = sub_share_f64 * (f64::from(def_target_sum_bps) / 100.0);
        let etf_tot_pct = sub_share_f64 * (f64::from(etf_sum_bps) / 100.0);
        let t_tot_pct = (actual_t_notional / total_eq_f64.max(1.0)) * 100.0;
        let short_tot_pct = (actual_short_notional / total_eq_f64.max(1.0)) * 100.0;
        let gross_tot_pct = alpha_tot_pct + def_tot_pct + etf_tot_pct + t_tot_pct + short_tot_pct;

        self.sum_alpha_tot_pct += alpha_tot_pct;
        self.sum_def_tot_pct += def_tot_pct;
        self.sum_etf_tot_pct += etf_tot_pct;
        self.sum_t_tot_pct += t_tot_pct;
        self.sum_short_tot_pct += short_tot_pct;
        self.sum_gross_tot_pct += gross_tot_pct;
        self.sum_held_stocks += (merged_stocks.len() + locked.locked.len()) as f64;
        self.rebal_days += 1;
        Ok(())
    }

    fn on_finish(&mut self, ctx: &mut FinishContext<'_>) -> StrategyResult<()> {
        let d = (self.rebal_days.max(1)) as f64;
        let avg_fut_margin = if self.fut_margin_days > 0 {
            self.sum_fut_margin_ratio / (self.fut_margin_days as f64) * 100.0
        } else {
            0.0
        };
        let avg_beta = if self.beta_days > 0 {
            self.sum_beta / (self.beta_days as f64)
        } else {
            1.0
        };
        ctx.info(&format!(
            "[RISK_SUMMARY] rebal_days={} avg_alpha_tot={:.2}% avg_def_tot={:.2}% avg_etf_tot={:.2}% avg_t_tot={:.2}% avg_short_tot={:.2}% avg_gross_tot={:.2}% avg_held_stocks={:.1} bond_days={} gold_days={} avg_fut_margin={:.1}% max_fut_margin={:.1}% t_days={} t_rolls={} hedge_mode={} hedge_days={} dyn_full={} dyn_half={} dyn_off={} avg_beta={:.3} rolls={} xfer_to_fut={} xfer_to_stock={}",
            self.rebal_days,
            self.sum_alpha_tot_pct / d,
            self.sum_def_tot_pct / d,
            self.sum_etf_tot_pct / d,
            self.sum_t_tot_pct / d,
            self.sum_short_tot_pct / d,
            self.sum_gross_tot_pct / d,
            self.sum_held_stocks / d,
            self.bond_days,
            self.gold_days,
            avg_fut_margin,
            self.max_fut_margin_ratio * 100.0,
            self.t_days,
            self.t_rolls,
            self.params.alpha_hedge_mode,
            self.hedge_days,
            self.dyn_full_days,
            self.dyn_half_days,
            self.dyn_off_days,
            avg_beta,
            self.rolls,
            self.transfers_to_fut,
            self.transfers_to_stock,
        ));
        Ok(())
    }
}

export_strategy!(Mf5dBarbell);
