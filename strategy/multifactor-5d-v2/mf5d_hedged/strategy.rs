use qsuite_strategy_sdk::*;
use std::collections::BTreeMap;

const MIN_TRANSFER_YUAN: i64 = 100_000;
const FUT_MARGIN_RATE: f64 = 0.12;
const FUT_MAX_MARGIN_USE: f64 = 0.65;
const ONE_YI: i64 = 100_000_000;
const ONE_WAN: i64 = 10_000;
const BPS_DENOM_I128: i128 = 10_000;

#[derive(StrategyParams, Clone)]
struct Params {
    #[param(default = 50, range = 5..=200, desc = "目标持仓股票数")]
    top_k: usize,
    #[param(default = 80, range = 5..=300, desc = "存量持仓缓冲带上限")]
    hold_buffer_k: usize,
    #[param(default = 5, range = 1..=20, desc = "错峰滚动批次数")]
    tranches: usize,
    #[param(default = 16, range = 1..=100, desc = "单申万行业最大权重占比(%)")]
    max_sector_pct: usize,
    #[param(default = 20, range = 0..=500, desc = "最小流通市值门槛(亿元)")]
    min_circ_cap_yi: i64,
    #[param(default = 3000, range = 0..=50000, desc = "20日均成交额门槛(万元)")]
    min_avg_amt_wan: i64,
    #[param(default = 9300, range = 1000..=9800, desc = "股票子账户目标仓位上限(bps)")]
    max_stock_util_bps: i32,
    #[param(default = 20, range = 0..=50, desc = "股票相对调仓死区(%)")]
    deadband_pct: u32,
    #[param(default = "IC", choices = ["IC", "IM", "IM_OR_IC"], desc = "对冲股指期货品种(IC/IM/IM_OR_IC)")]
    hedge_product: String,
    #[param(default = 0, range = 0..=15000, desc = "对冲比例(bps，0=不对冲)")]
    hedge_ratio_bps: i32,
    #[param(default = "STATIC", choices = ["STATIC", "TREND_BASIS"], desc = "对冲触发模式(STATIC/TREND_BASIS)")]
    hedge_mode: String,
    #[param(default = 8, range = 1..=30, desc = "TREND_BASIS模式下年化贴水容忍上限(%)，超限减半对冲")]
    basis_cap_pct: usize,
    #[param(default = 0, range = 0..=10000, desc = "国债期货T多头目标名义权重(bps，占总权益)")]
    treasury_long_bps: i32,
    #[param(default = 0, range = 0..=8000, desc = "10年国债ETF(511260.SH)目标权重(bps，占股票子账户)")]
    bond_etf_bps: i32,
    #[param(default = 0, range = 0..=5000, desc = "黄金ETF(518880.SH)目标权重(bps，占股票子账户)")]
    gold_etf_bps: i32,
    #[param(default = true, desc = "是否按持仓60日滚动Beta缩放对冲手数")]
    use_beta_scaling: bool,
    #[param(default = 60, range = 20..=120, desc = "滚动Beta估计窗口(交易日)")]
    beta_window: usize,
    #[param(default = 8, range = 0..=50, desc = "期货目标手数死区(%)")]
    hedge_deadband_pct: usize,
    #[param(default = 2000, range = 500..=4000, desc = "期货子账户目标权益占比(bps)")]
    fut_target_share_bps: i32,
    #[param(default = 1500, range = 500..=3500, desc = "期货子账户最低权益占比触发补水(bps)")]
    fut_min_share_bps: i32,
    #[param(default = 2700, range = 1000..=5000, desc = "期货子账户最高权益占比触发回流(bps)")]
    fut_max_share_bps: i32,
}

#[derive(Default)]
struct Mf5dHedged {
    params: Params,
    book: Option<StaggeredWeightBook>,
    day_idx: usize,
    rebal_days: usize,
    hedge_days: usize,
    rolls: usize,
    transfers_to_fut: usize,
    transfers_to_stock: usize,
    sum_stock_budget_bps: f64,
    sum_beta: f64,
    beta_days: usize,
    sum_short_ratio: f64,
    sum_margin_use_ratio: f64,
    max_margin_use_ratio: f64,
    sum_held_stocks: f64,
    sum_skipped_limit_up: usize,
    sum_skipped_sector: usize,
    last_fut_lots: i64,
    last_t_lots: i64,
    hedge_skip_no_dom: usize,
    ic_days: usize,
    im_days: usize,
    in_bear_regime: bool,
    dyn_full_days: usize,
    dyn_half_days: usize,
    dyn_off_days: usize,
    t_days: usize,
    t_rolls: usize,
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

impl Strategy for Mf5dHedged {
    type Params = Params;

    fn metadata(&self) -> StrategyMeta {
        StrategyMeta {
            name: "mf5d_hedged".into(),
            version: "2.1.0".into(),
            description: "5日错峰多因子选股 + IC/IM动态对冲 + 国债期货T/ETF避险（ABI v5）".into(),
        }
    }

    fn init(&mut self, _ctx: &mut InitContext<'_>, params: Self::Params) -> StrategyResult<()> {
        if params.hold_buffer_k < params.top_k {
            return Err(format!(
                "hold_buffer_k ({}) must be >= top_k ({})",
                params.hold_buffer_k, params.top_k
            ));
        }
        if params.fut_min_share_bps > params.fut_target_share_bps
            || params.fut_target_share_bps > params.fut_max_share_bps
        {
            return Err("require fut_min_share_bps <= fut_target_share_bps <= fut_max_share_bps".into());
        }
        self.book = Some(StaggeredWeightBook::with_warmup_mode(
            params.tranches,
            TrancheWarmupMode::Immediate,
        ));
        self.params = params;
        Ok(())
    }

    fn on_bar_open(&mut self, ctx: &mut BarOpenContext<'_>) -> StrategyResult<()> {
        let rows = ctx.factors("signal");
        if rows.is_empty() {
            return Ok(());
        }
        let has_fut_sub = (self.params.hedge_ratio_bps > 0 || self.params.treasury_long_bps > 0)
            && ctx.subportfolios().len() >= 2
            && ctx.subportfolios()[1].kind == SubPortfolioKind::IndexFutures;

        // 1. SubPortfolio cash rebalancing (keep futures margin healthy, recycle excess to stocks).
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
                // Keep at least 1.0x current margin_used as free cash buffer in futures account.
                let transferable_raw = excess_raw.min(fut_avail.saturating_sub(margin_used)).max(0);
                if transferable_raw >= min_transfer.raw() {
                    let amt = Money::from_raw(transferable_raw, total_eq.currency, total_eq.scale);
                    if ctx.transfer_cash(1, 0, amt).is_ok() {
                        self.transfers_to_stock += 1;
                    }
                }
            }
        }

        // 2. Stock Sleeve (SubPortfolio 0) — 5-day staggered book + SDK ThreePassExecutor.
        // PR #212: ThreePassExecutor natively scales target weights against subportfolios()[0].total_equity.
        let total_eq = ctx.account().total_equity;
        let stock_budget_bps = if has_fut_sub && fut_needs_cash {
            self.params.max_stock_util_bps.saturating_sub(500).max(0)
        } else {
            self.params.max_stock_util_bps
        };

        let mut etf_weights: BTreeMap<Symbol, i32> = BTreeMap::new();
        if self.params.bond_etf_bps > 0 {
            let sym = Symbol::from_str("511260.SH");
            if ctx.bar(sym).is_some() {
                etf_weights.insert(sym, self.params.bond_etf_bps);
            }
        }
        if self.params.gold_etf_bps > 0 {
            let sym = Symbol::from_str("518880.SH");
            if ctx.bar(sym).is_some() {
                etf_weights.insert(sym, self.params.gold_etf_bps);
            }
        }
        let etf_sum_bps: i32 = etf_weights.values().copied().sum();
        let stock_sleeve_bps = stock_budget_bps.saturating_sub(etf_sum_bps).max(0);

        let ranked = ranked_factor_symbols(ctx.factors("signal"));
        let locked = LockedPositions::scan(ctx, Some(SecurityType::Stock))?;
        let locked_sub_bps = if has_fut_sub {
            let sub_share_bps = money_to_bps(ctx.subportfolios()[0].total_equity, total_eq).max(1);
            ((i64::from(locked.locked_bps) * BPS_DENOM_I128 as i64) / i64::from(sub_share_bps))
                .clamp(0, i64::from(stock_sleeve_bps)) as i32
        } else {
            locked.locked_bps.clamp(0, stock_sleeve_bps)
        };

        let mut filter = PoolFilter::default();
        filter.security_type = Some(SecurityType::Stock);
        filter.min_list_days = 60;
        filter.exclude_star = true;
        filter.exclude_st = true;
        filter.exclude_suspended = true;
        if self.params.min_circ_cap_yi > 0 {
            filter.min_circ_cap = Some(Money::cny_yuan(
                self.params.min_circ_cap_yi.saturating_mul(ONE_YI),
            ));
        }
        if self.params.min_avg_amt_wan > 0 {
            filter.min_avg_amount = Some(Money::cny_yuan(
                self.params.min_avg_amt_wan.saturating_mul(ONE_WAN),
            ));
        }

        let sel_cfg = TopKBufferConfig::new(
            self.params.top_k,
            self.params.hold_buffer_k,
            self.params.max_sector_pct,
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
        self.sum_skipped_limit_up += sel.skipped_limit_up;
        self.sum_skipped_sector += sel.skipped_sector_cap;

        let allocator = WeightAllocator::InvVol(InvVolConfig::default());
        let slot_weights = allocator.allocate_bps(ctx, &sel.selected, stock_sleeve_bps)?;

        let book = self
            .book
            .as_mut()
            .ok_or_else(|| "tranche book not initialized".to_owned())?;
        book.push_tranche(slot_weights)?;
        let stock_targets = book.target_weights_bps_with_locked(
            &locked.locked,
            locked_sub_bps,
            stock_sleeve_bps,
        );

        let mut executor = ThreePassExecutor::new()
            .with_stock_deadband(Deadband::RelativePct(self.params.deadband_pct as u16))
            .with_skip_deadband_on_entry(true)
            .with_max_total_weight_bps(stock_budget_bps)
            .with_cost_buffer_bps(80);
        if etf_weights.is_empty() {
            executor.execute(ctx, &stock_targets)?;
        } else {
            executor = executor.with_etf_deadband(Deadband::Bps(100));
            executor.execute_with_etf(ctx, &stock_targets, &etf_weights, locked_sub_bps)?;
        }

        let stock_target_sum_bps: i32 = stock_targets.values().copied().sum();
        let total_target_stock_bps = stock_target_sum_bps.saturating_add(locked_sub_bps);
        let stock_sub_eq_f64 = if has_fut_sub {
            ctx.subportfolios()[0].total_equity.to_f64()
        } else {
            total_eq.to_f64()
        };
        let portfolio_stock_target_bps = if has_fut_sub {
            (stock_sub_eq_f64 / total_eq.to_f64().max(1.0)) * f64::from(total_target_stock_bps)
        } else {
            f64::from(total_target_stock_bps)
        };
        self.sum_stock_budget_bps += portfolio_stock_target_bps;
        self.sum_held_stocks += (stock_targets.len() + locked.locked.len()) as f64;
        self.rebal_days += 1;

        // 3. Index Futures Hedge Sleeve (SubPortfolio 1, real CFFEX IC / IM short)
        //    + Optional Treasury Bond Futures T Long Carry Sleeve (PositionSide::Long).
        let mut eq_short_margin = 0.0_f64;
        if has_fut_sub && self.params.hedge_ratio_bps > 0 && !stock_targets.is_empty() {
            let (dom_opt, idx_sym, is_im) = match self.params.hedge_product.as_str() {
                "IM" => (ctx.dominant_future(FutureProduct::Im), "000852.SH", true),
                "IM_OR_IC" => {
                    if let Some(d) = ctx.dominant_future(FutureProduct::Im) {
                        (Some(d), "000852.SH", true)
                    } else {
                        (ctx.dominant_future(FutureProduct::Ic), "000905.SH", false)
                    }
                }
                _ => (ctx.dominant_future(FutureProduct::Ic), "000905.SH", false),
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
                        let equity_f64 = total_eq.to_f64();
                        let fut_eq_f64 = ctx.subportfolios()[1].total_equity.to_f64();
                        if contract_notional > 0.0 && equity_f64 > 0.0 && fut_eq_f64 > 0.0 {
                            let eff_hedge_ratio_bps = if self.params.hedge_mode == "TREND_BASIS" {
                                let idx_hist = ctx.index_history(Symbol::from_str(idx_sym), 60);
                                if idx_hist.len() >= 20 {
                                    let closes: Vec<f64> = idx_hist
                                        .iter()
                                        .filter_map(|b| (!b.close.is_none()).then(|| b.close.to_f64()))
                                        .collect();
                                    if closes.len() >= 20 {
                                        let idx_close = *closes.last().unwrap_or(&0.0);
                                        let ma60 = closes.iter().sum::<f64>() / (closes.len() as f64);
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
                                                let dte = days_between(today, info.delist_date).max(10) as f64;
                                                let ann_basis = (pre_s / idx_close - 1.0) * (365.0 / dte);
                                                let limit = -(self.params.basis_cap_pct as f64 / 100.0);
                                                if ann_basis >= limit {
                                                    self.dyn_full_days += 1;
                                                    self.params.hedge_ratio_bps
                                                } else {
                                                    self.dyn_half_days += 1;
                                                    self.params.hedge_ratio_bps / 2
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
                                self.params.hedge_ratio_bps
                            };

                            let port_beta = if eff_hedge_ratio_bps > 0 && self.params.use_beta_scaling {
                                match estimate_portfolio_beta(
                                    ctx,
                                    &stock_targets,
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

                            let stock_notional =
                                stock_sub_eq_f64 * (f64::from(total_target_stock_bps) / 10_000.0);
                            let target_lots = if eff_hedge_ratio_bps == 0 {
                                0
                            } else {
                                let target_short_notional = stock_notional
                                    * port_beta
                                    * (f64::from(eff_hedge_ratio_bps) / 10_000.0);
                                let raw_lots = (target_short_notional / contract_notional).round() as i64;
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

                            let actual_short_notional =
                                (self.last_fut_lots as f64) * contract_notional;
                            eq_short_margin = actual_short_notional * FUT_MARGIN_RATE;
                            let short_ratio = actual_short_notional / stock_notional.max(1.0);
                            self.sum_short_ratio += short_ratio;
                            if self.params.treasury_long_bps == 0 {
                                let margin_use = eq_short_margin / fut_eq_f64;
                                self.sum_margin_use_ratio += margin_use;
                                if margin_use > self.max_margin_use_ratio {
                                    self.max_margin_use_ratio = margin_use;
                                }
                            }
                            if is_im {
                                self.im_days += 1;
                            } else {
                                self.ic_days += 1;
                            }
                            self.hedge_days += 1;
                        }
                    }
                }
            } else {
                self.hedge_skip_no_dom += 1;
            }
        }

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
                        let equity_f64 = total_eq.to_f64();
                        if t_notional > 0.0 && fut_eq_f64 > 0.0 && equity_f64 > 0.0 {
                            let target_t_notional =
                                equity_f64 * (f64::from(self.params.treasury_long_bps) / 10_000.0);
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
                            let comb_margin = (eq_short_margin
                                + (self.last_t_lots as f64) * t_notional * FUT_MARGIN_RATE)
                                / fut_eq_f64;
                            self.sum_margin_use_ratio += comb_margin;
                            if comb_margin > self.max_margin_use_ratio {
                                self.max_margin_use_ratio = comb_margin;
                            }
                            if self.last_t_lots > 0 {
                                self.t_days += 1;
                            }
                        }
                    }
                }
            }
        }

        self.day_idx += 1;
        Ok(())
    }

    fn on_finish(&mut self, ctx: &mut FinishContext<'_>) -> StrategyResult<()> {
        let avg_stock_pct = if self.rebal_days > 0 {
            self.sum_stock_budget_bps / (self.rebal_days as f64) / 100.0
        } else {
            0.0
        };
        let avg_held = if self.rebal_days > 0 {
            self.sum_held_stocks / (self.rebal_days as f64)
        } else {
            0.0
        };
        let avg_beta = if self.beta_days > 0 {
            self.sum_beta / (self.beta_days as f64)
        } else {
            1.0
        };
        let avg_short_pct = if self.hedge_days > 0 {
            self.sum_short_ratio / (self.hedge_days as f64) * 100.0
        } else {
            0.0
        };
        let margin_denom = self.hedge_days.max(self.t_days);
        let avg_margin_pct = if margin_denom > 0 {
            self.sum_margin_use_ratio / (margin_denom as f64) * 100.0
        } else {
            0.0
        };
        ctx.info(&format!(
            "[RISK_SUMMARY] rebal_days={} avg_stock_target={:.2}% avg_held={:.1} skip_lu={} skip_sec={} hedge_mode={} hedge_days={} hedge_product={} ic_days={} im_days={} dyn_full={} dyn_half={} dyn_off={} t_days={} t_rolls={} bond_etf_bps={} gold_etf_bps={} hedge_ratio_bps={} avg_beta={:.3} avg_short_of_stock={:.1}% avg_fut_margin={:.1}% max_fut_margin={:.1}% rolls={} xfer_to_fut={} xfer_to_stock={} skip_no_dom={}",
            self.rebal_days,
            avg_stock_pct,
            avg_held,
            self.sum_skipped_limit_up,
            self.sum_skipped_sector,
            self.params.hedge_mode,
            self.hedge_days,
            self.params.hedge_product,
            self.ic_days,
            self.im_days,
            self.dyn_full_days,
            self.dyn_half_days,
            self.dyn_off_days,
            self.t_days,
            self.t_rolls,
            self.params.bond_etf_bps,
            self.params.gold_etf_bps,
            self.params.hedge_ratio_bps,
            avg_beta,
            avg_short_pct,
            avg_margin_pct,
            self.max_margin_use_ratio * 100.0,
            self.rolls,
            self.transfers_to_fut,
            self.transfers_to_stock,
            self.hedge_skip_no_dom,
        ));
        Ok(())
    }
}

export_strategy!(Mf5dHedged);
