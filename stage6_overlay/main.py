# region imports
from AlgorithmImports import *
from combine import DEFAULT_FAMILY_WEIGHTS
from rules import DEFAULT_RULES
from forecast import ForecastSystem, DEFAULT_FDM, FORECAST_CAP, DEFAULT_MIN_TRADE
from rates import StepRate, parse_fred_csv, FRED_DTB3_URL
from rules import Funding, CARRY_MODELS, IB_LONG_SPREAD, IB_CASH_SPREAD, IB_BORROW_FEE
from interest import IbkrInterest, INTEREST_MODES
from overlay import RiskOverlay, RISK_LIMIT_X, JUMP_LIMIT_X, CORR_LIMIT_X, CORR_WINDOW
# endregion


class CarverRiskOverlaySystem(QCAlgorithm):
    """
    Stage 6: Stage 5 plus a portfolio risk overlay (carver_lib/overlay.py).

    Every day, after the 2x leverage cap, the overlay measures the risk of the whole target
    portfolio and, if it is above a limit, scales every target (and buffer) by one factor:
      estimated risk     sqrt(v' C v), v = weight x instrument risk, C = 125-day correlations
                         limit 1.5 x target risk (18%)
      correlation risk   sum |v| (all correlations at +/-1), limit 3.25 x target risk (39%)
      jump risk          as estimated risk with each ETF's 99th-percentile risk; off by default
    Limits are Carver's ("Advanced Futures Trading Strategies", risk overlay), scaled from his 20%
    risk target to our 12%. Fixed from the book, not tuned. No P&L or drawdown input.

    Overlay parameters:
      overlay         on (default) / off. off must reproduce Stage 5 exactly (regression check).
      risk_limit_x    1.5    estimated-risk limit, multiple of target_risk (0 = off)
      corr_limit_x    3.25   correlation-risk limit, multiple of target_risk (0 = off)
      jump_limit_x    0      jump-risk limit (0 = off; Carver's value 3.5)
      corr_window     125    days of returns for the correlation matrix

    Everything below is Stage 5, unchanged:

    Stage 5: non-binary forecasts ("Leveraged Trading": forecast scaling, capping, FDM).

    Same rules, weights (30/30/40), universe, risk target, IDM, leverage cap, daily re-sizing and
    buffer as Stage 4. What changes is the size of each position:
      - each rule gives a forecast = raw x fixed scalar, capped at +/-20 (average |forecast| ~ 10)
            mac       (fast MA - slow MA) / (price x risk / 16)
            breakout  smoothed position in the n-day range
            carry     (distribution yield - funding) / risk
      - combined = FDM x weighted average of the forecasts, capped at +/-20 (one FDM for all ETFs)
      - target = combined / 10 x average position, average position as Stage 4
      - outside target +/- buffer x average position, trade to the nearest edge (no special case
        for sign changes: a weak forecast that crosses zero moves the position only a little)
    Scalars and FDM are fixed in carver_lib/forecast.py (research/forecast_scalars.py).

    Check before comparing: forecast_mode=binary (every forecast +/-10 by the Stage 3 vote, Stage 4
    order logic) must reproduce Stage 4 run with the same buffer, rf_source and funding_spread.

    Parameters (all optional; Stage 4 names where shared):
      symbols, target_risk, idm, allow_short, max_leverage, start_year, end_year, cash
      rules, ma_type, w_mac, w_breakout, w_carry, funding_spread, funding_rate, warmup_days
      rf_source, dtb3_key, dtb3_url
      buffer          default 0.20 here (Stage 4: 0.10)
      rf_source       default dtb3 here (Stage 4: lean); funding_spread default 0.01 (Stage 4: 0)
      fdm             forecast diversification multiplier, default 1.5
      carry_scalar    default 140 with carry_model=asym, 60 with sym (ETF estimates); 30 = Carver's
      forecast_mode   scaled (default) or binary (regression check against Stage 4)
      min_trade       skip buffer resizes worth less than this many dollars; default 5000 (from IB's
                      $1 minimum per order and ~2 bp proportional cost), 0 in binary mode

    Carry funding and broker interest (all stages with carry, same names):
      carry_model     "asym" (default): long carry = yield - (rf + long_spread); short carry =
                      max(0, rf - cash_spread) - borrow_fee - yield; carry votes 0 when neither
                      side is positive. "sym": the earlier rule, yield - (rf + funding_spread)
                      for both sides (funding_spread is used only here).
      long_spread     0.015  IBKR Pro margin loan, benchmark + 1.5% (first $100k)
      cash_spread     0.005  IBKR Pro credit interest, benchmark - 0.5%, floored at 0
      borrow_fee      0.0025 stock borrow fee on short market value (liquid ETFs, assumption)
      interest        "ibkr" (default): book IB's daily interest in the cash balance (LEAN books
                      none): tiered margin interest on a negative cash balance, credit interest on
                      cash above $10k, borrow fee on shorts (carver_lib/interest.py). "none": no
                      interest, as before. Benchmark = the rf_source rate (use rf_source=dtb3).
      Earlier results: carry_model=sym interest=none (plus the run's own rf_source/spread).
    """

    def initialize(self):
        self.set_start_date(int(self._param("start_year", 2008)), 1, 1)
        self.set_end_date(int(self._param("end_year", 2025)), 12, 31)
        self.set_cash(float(self._param("cash", 100_000)))
        self.set_brokerage_model(BrokerageName.INTERACTIVE_BROKERS_BROKERAGE, AccountType.MARGIN)

        default_universe = "SPY,EFA,EEM,VNQ,IEF,TLT,GLD,DBC,FXE,FXY"
        tickers = [t.strip().upper() for t in self._param("symbols", default_universe).split(",") if t.strip()]
        self.target_risk = float(self._param("target_risk", 0.12))
        self.idm = float(self._param("idm", 2.0))
        self.max_leverage = float(self._param("max_leverage", 2.0))
        self.weight = 1.0 / len(tickers)
        allow_short = str(self._param("allow_short", "true")).lower() == "true"
        buffer_fraction = float(self._param("buffer", 0.20))
        fdm = float(self._param("fdm", DEFAULT_FDM))
        forecast_mode = str(self._param("forecast_mode", "scaled")).lower()
        cs = self._param("carry_scalar", "")
        carry_scalar = float(cs) if cs not in (None, "") else None
        # Cost-based minimum resize in dollars. Default $5,000 (forecast.py); 0 in binary mode so the
        # Stage 4 regression check is unchanged, unless min_trade is set explicitly.
        min_trade = float(self._param("min_trade", DEFAULT_MIN_TRADE if forecast_mode == "scaled" else 0))

        rules_spec = self._param("rules", DEFAULT_RULES)
        ma_type = self._param("ma_type", "sma")
        family_weights = {
            "mac": float(self._param("w_mac", DEFAULT_FAMILY_WEIGHTS["mac"])),
            "breakout": float(self._param("w_breakout", DEFAULT_FAMILY_WEIGHTS["breakout"])),
            "carry": float(self._param("w_carry", DEFAULT_FAMILY_WEIGHTS["carry"])),
        }
        funding_spread = float(self._param("funding_spread", 0.01))
        self.funding_spread = funding_spread
        self.fixed_funding_rate = float(self._param("funding_rate", 0.02))
        self._setup_funding()
        self._rf_date, self._rf = None, None
        self._rf_warned = False
        self._rf_source = "LEAN"          # "LEAN", "DTB3", "UST3M" or "fixed" (fallback)
        self._rf_logged = None            # last rate written to the log
        self._rf_quarter = None           # (year, quarter) of the last periodic log

        # Dashboard chart for the rate the carry rule uses, in percent (same units as FRED DTB3)
        rf_chart = Chart("Risk-free rate (%)")
        rf_chart.add_series(Series("LEAN risk-free", SeriesType.LINE, 0, "%"))
        rf_chart.add_series(Series("Risk-free used", SeriesType.LINE, 0, "%"))
        rf_chart.add_series(Series("Carry funding (rf + spread)", SeriesType.LINE, 0, "%"))
        self.add_chart(rf_chart)

        self.systems = {}
        for t in tickers:
            sec = self.add_equity(t, Resolution.DAILY)
            sec.set_leverage(4)  # broker margin headroom; real exposure is capped by max_leverage
            self.systems[sec.symbol] = ForecastSystem(
                rules_spec=rules_spec, family_weights=family_weights, ma_type=ma_type,
                funding_spread=funding_spread, carry_model=self.carry_model,
                funding=self.funding_terms, allow_short=allow_short,
                buffer_fraction=buffer_fraction, fdm=fdm, forecast_mode=forecast_mode,
                carry_scalar=carry_scalar, min_trade=min_trade)

        first = next(iter(self.systems.values()))
        self.debug("Rule weights: " + ", ".join(f"{k} {v:.3f}" for k, v in first.weights.items()))
        self.debug("Forecast scalars: " + ", ".join(f"{k} {v:g}" for k, v in first.scalars.items()))
        self.debug(f"Stage 5: forecast_mode {forecast_mode}, FDM {fdm:g}, cap +/-{FORECAST_CAP:g}, "
                   f"buffer {buffer_fraction:.0%}, min_trade ${min_trade:,.0f}")

        self.set_warm_up(timedelta(days=int(self._param("warmup_days", 550))))
        self._lean_rates = None   # LEAN's primary-credit provider, kept for the chart
        self._rf_series = None    # StepRate when rf_source is dtb3 / treasury
        self._treasury = None     # US Treasury yield curve symbol (rf_source=treasury)
        self._lean_rf_value = None
        self._rf_model_checked = False
        self.rf_source = self._param("rf_source", "dtb3").strip().lower()
        if self.rf_source != "lean":
            self._setup_external_rate()
        self.set_benchmark("SPY")
        self.counts = {"open": 0, "flip": 0, "adjust": 0}
        self._fc_sum, self._fc_n, self._fc_capped = 0.0, 0, 0
        self.capped_days, self.trading_days = 0, 0
        self._setup_overlay(tickers)

    def _param(self, name, default):
        v = self.get_parameter(name)
        return default if v is None or v == "" else v

    # ------------------------------------------------------------------
    # Risk-free rate other than LEAN's default (rf_source = dtb3 / treasury)
    def _setup_external_rate(self):
        try:
            self._lean_rates = InterestRateProvider()
        except Exception as e:
            self.debug(f"LEAN InterestRateProvider not available for the chart ({e})")
        src = self.rf_source
        if src == "dtb3":
            pts = self._load_dtb3()
            if pts:
                # DTB3 for day t is published on t+1: use values up to the day before.
                self._rf_series = StepRate(pts, lag_days=1, name="DTB3")
                self._rf_source = "DTB3"
            else:
                self.debug("DTB3 not available; falling back to rf_source=treasury")
                src = "treasury"
        if src == "treasury":
            try:
                self._treasury = self.add_data(USTreasuryYieldCurveRate, "USTYCR", Resolution.DAILY).symbol
                # Filled in on_data as each day's yields arrive (warm-up included), so no look-ahead.
                self._rf_series = StepRate(lag_days=0, name="UST3M")
                self._rf_source = "UST3M"
            except Exception as e:
                self.debug(f"US Treasury yield curve not available ({e}); using LEAN's default rate")
                self._rf_series, self._rf_source = None, "LEAN"
        if src not in ("dtb3", "treasury"):
            self.debug(f"Unknown rf_source '{self.rf_source}'; using LEAN's default rate")
        if self._rf_series is not None:
            try:
                self.set_risk_free_interest_rate_model(SeriesRiskFreeModel(self))
            except Exception as e:
                self.debug(f"Could not install {self._rf_source} as the risk-free model ({e}); "
                           f"carry uses it, QC's Sharpe still uses LEAN's default")

    def _load_dtb3(self):
        key = self._param("dtb3_key", "DTB3.csv")
        text, where = None, None
        try:
            if self.object_store.contains_key(key):
                text, where = self.object_store.read(key), f"Object Store '{key}'"
        except Exception as e:
            self.debug(f"Object Store read of '{key}' failed ({e})")
        if not text:
            url = self._param("dtb3_url", FRED_DTB3_URL)
            try:
                text, where = self.download(url), url
            except Exception as e:
                self.debug(f"Download of {url} failed ({e})")
        pts = parse_fred_csv(text) if text else []
        if pts:
            self.debug(f"DTB3 from {where}: {len(pts)} days, {pts[0][0]} to {pts[-1][0]}, "
                       f"last {pts[-1][1]:.2%}")
            end = datetime(int(self._param("end_year", 2025)), 12, 1).date()
            if pts[-1][0] < end:
                self.debug(f"DTB3 ends {pts[-1][0]}, before the backtest end; the last value is carried forward")
        elif text:
            self.debug(f"DTB3 from {where} had no usable rows (first 80 chars: {text[:80]!r})")
        return pts

    def _series_rate(self, when):
        """Rate from the external series, else the first value it has, else LEAN / fixed."""
        rf = self._rf_series.rate_at(when) if self._rf_series is not None else None
        if rf is None and self._rf_series is not None and len(self._rf_series):
            rf = self._rf_series.values[0]
        if rf is None:
            rf = self._lean_rate(when)
        return rf if rf is not None else self.fixed_funding_rate

    def _lean_rate(self, when):
        try:
            if self._lean_rates is not None:
                return float(self._lean_rates.get_interest_rate(when))
            return float(self.risk_free_interest_rate_model.get_interest_rate(when))
        except Exception:
            return None

    def _risk_free_rate(self):
        """Annual risk-free rate (decimal), once per day: LEAN's model or the rf_source series."""
        today = self.time.date()
        if self._rf_date == today:
            return self._rf
        if self._rf_series is not None:
            rf = self._series_rate(self.time)
            self._lean_rf_value = self._lean_rate(self.time)
            if not self._rf_model_checked:
                self._rf_model_checked = True
                try:
                    qc = float(self.risk_free_interest_rate_model.get_interest_rate(self.time))
                    self.debug(f"Risk-free model check {today}: {self._rf_source} {rf:.2%}, "
                               f"QC model returns {qc:.2%} (should match)")
                except Exception as e:
                    self.debug(f"Risk-free model check failed ({e})")
            changed = False   # daily series: log quarterly only, plot weekly
            self._rf_date, self._rf = today, rf
            self._log_risk_free(today, rf, changed)
            return rf
        try:
            rf = float(self.risk_free_interest_rate_model.get_interest_rate(self.time))
            self._rf_source = "LEAN"
        except Exception as e:  # older LEAN or model not available
            if not self._rf_warned:
                self.debug(f"Risk-free model unavailable ({e}); using fixed funding_rate {self.fixed_funding_rate:.2%}")
                self._rf_warned = True
            rf = self.fixed_funding_rate
            self._rf_source = "fixed"
        changed = self._rf is not None and rf != self._rf
        self._lean_rf_value = rf
        self._rf_date, self._rf = today, rf
        self._log_risk_free(today, rf, changed)
        return rf

    def _log_risk_free(self, today, rf, changed):
        """Plot the rate on every change (exact step dates) and log it on change and once a quarter."""
        quarter = (today.year, (today.month - 1) // 3)
        if changed or self._rf_logged is None:
            prev = "start" if self._rf_logged is None else f"{self._rf_logged:.2%}"
            self.log(f"RF {today}: {prev} -> {rf:.2%} (source {self._rf_source}, "
                     f"carry funding {self._carry_funding(rf):.2%})")
            self._rf_logged, self._rf_quarter = rf, quarter
            self._plot_risk_free(rf)
        elif quarter != self._rf_quarter:
            self.log(f"RF {today}: {rf:.2%} (source {self._rf_source}, "
                     f"carry funding {self._carry_funding(rf):.2%})")
            self._rf_quarter = quarter

    def _plot_risk_free(self, rf):
        if self._lean_rf_value is not None:
            self.plot("Risk-free rate (%)", "LEAN risk-free", 100.0 * self._lean_rf_value)
        self.plot("Risk-free rate (%)", "Risk-free used", 100.0 * rf)
        self.plot("Risk-free rate (%)", "Carry funding (rf + spread)", 100.0 * self._carry_funding(rf))
        if self.carry_model == "asym":
            self.plot("Risk-free rate (%)", "Short credit (asym)", 100.0 * self.funding_terms.short_credit(rf))

    def _current_shares(self, symbol):
        """Shares held plus shares in orders sent but not yet filled."""
        pending = sum(o.quantity for o in self.transactions.get_open_orders(symbol))
        return int(self.portfolio[symbol].quantity + pending)

    # ------------------------------------------------------------------
    def on_data(self, data: Slice):
        today = self.time.date()

        # ---- 3-month Treasury yield (rf_source=treasury), percent -> decimal ----
        if self._treasury is not None:
            try:
                if data.contains_key(self._treasury):
                    pt = data[self._treasury]
                    if pt.three_month is not None:
                        self._rf_series.add(pt.time, float(pt.three_month) / 100.0)
            except Exception as e:
                self.debug(f"Treasury yield read failed on {today} ({e})")

        # ---- distributions (dividends / bond coupons) for carry, as Stage 3 ----
        for symbol in list(data.dividends.keys()):
            sys = self.systems.get(symbol)
            if sys is None:
                continue
            div = data.dividends[symbol]
            ref = float(getattr(div, "reference_price", 0) or 0)
            if ref <= 0:
                ref = float(self.securities[symbol].price)
            sys.add_distribution(today, float(div.distribution), ref)

        rf = self._risk_free_rate()
        self._accrue_interest(rf)
        equity = float(self.portfolio.total_portfolio_value)

        # ---- 1. targets for every ETF with a bar today ----
        plan = {}
        for symbol, sys in self.systems.items():
            bar = data.bars.get(symbol)
            if bar is None:
                continue
            close = float(bar.close)
            sys.add_close(close, today, rf)
            if self.overlay is not None:
                self.overlay.update(symbol.value, close, sys.instrument_risk())
            if self.is_warming_up or not sys.ready:
                continue
            fc, target, avg = sys.target(equity, self.target_risk, close, self.weight, self.idm)
            plan[symbol] = (sys, close, fc, target, avg)
            self._fc_sum += abs(fc)
            self._fc_n += 1
            self._fc_capped += abs(fc) >= FORECAST_CAP - 1e-9

        if self.overlay is not None:
            self.overlay.end_of_day({s.value for s in self.systems if data.bars.get(s) is not None})
        if self.is_warming_up or not plan:
            return

        # ---- 2. portfolio leverage cap: scale all targets by one factor ----
        # Gross target notional, using the held position for ETFs with no bar today.
        gross = sum(abs(t) * px for _, px, _, t, _ in plan.values())
        gross += sum(abs(float(self.portfolio[s].holdings_value)) for s in self.systems if s not in plan)
        scale = 1.0
        if gross > self.max_leverage * equity > 0:
            scale = self.max_leverage * equity / gross
            self.capped_days += 1
        self.trading_days += 1

        # ---- 2b. risk overlay: one more factor for all targets (Stage 6) ----
        overlay = 1.0
        if self.overlay is not None and equity > 0:
            weights = {s.value: t * scale * px / equity for s, (_, px, _, t, _) in plan.items()}
            risks = {s.value: sys.instrument_risk() for s, (sys, *_r) in plan.items()}
            overlay = self.overlay.multiplier(weights, risks)
            self._ov_sum += overlay
            self._ov_n += 1
        scale *= overlay

        # ---- 3. buffered trades ----
        for symbol, (sys, close, fc, target, avg) in plan.items():
            target, avg = target * scale, avg * scale
            current = self._current_shares(symbol)
            qty, reason = sys.order_for(current, fc, target, avg, close)
            if qty == 0:
                continue
            self.counts[reason] += 1
            risk = sys.instrument_risk()
            label = {"open": "Open", "flip": "Open", "adjust": "Adjust"}[reason]
            new = current + qty
            side = "long" if new > 0 else "short" if new < 0 else "flat"
            what = f"{label} {side}" + (" (flip)" if reason == "flip" else "")
            fcs = " ".join(f"{k}:{v:+.0f}" for k, v in sys.forecasts(close).items() if v is not None)
            self.market_on_open_order(
                symbol, qty,
                tag=f"{what}: {current:+d} -> {current + qty:+d} (target {target:+.0f}, "
                    f"buffer +/-{sys.buffer_fraction * avg:.0f}), forecast {fc:+.1f}, "
                    f"risk {risk:.1%} | {fcs}")

        # weekly plots keep the chart under QC's point limits
        if self.time.weekday() == 4:
            for symbol, (sys, close, fc, *_rest) in plan.items():
                self.plot("Combined forecast", symbol.value, fc)
            held = sum(abs(float(h.holdings_value)) for h in self.portfolio.values())
            self.plot("Gross leverage", "held", held / equity if equity > 0 else 0)
            self.plot("Gross leverage", "scale", scale)
            if self.overlay is not None and self.overlay.last:
                m = self.overlay.last
                self.plot("Risk overlay", "multiplier", m["multiplier"])
                for key, name in (("risk", "estimated risk"), ("corr", "correlation risk"),
                                  ("jump", "jump risk")):
                    if m.get(key) is not None:
                        self.plot("Portfolio risk (x target)", name, m[key] / self.target_risk)
            self._plot_risk_free(rf)

    # ------------------------------------------------------------------
    # Risk overlay (Stage 6)
    def _setup_overlay(self, tickers):
        self._ov_sum, self._ov_n = 0.0, 0
        mode = str(self._param("overlay", "on")).strip().lower()
        if mode not in ("on", "off"):
            raise ValueError("overlay must be 'on' or 'off'")
        if mode == "off":
            self.overlay = None
            self.debug("Stage 6: overlay off (must reproduce Stage 5)")
            return
        risk_x = float(self._param("risk_limit_x", RISK_LIMIT_X))
        corr_x = float(self._param("corr_limit_x", CORR_LIMIT_X))
        jump_x = float(self._param("jump_limit_x", JUMP_LIMIT_X))
        window = int(self._param("corr_window", CORR_WINDOW))
        self.overlay = RiskOverlay(tickers, target_risk=self.target_risk, risk_limit_x=risk_x,
                                   jump_limit_x=jump_x, corr_limit_x=corr_x, corr_window=window)
        lim = lambda x: f"{x * self.target_risk:.0%}" if x > 0 else "off"
        self.debug(f"Stage 6: overlay on, estimated risk <= {lim(risk_x)}, correlation risk <= "
                   f"{lim(corr_x)}, jump risk <= {lim(jump_x)}, {window}-day correlations")

    # ------------------------------------------------------------------
    # Carry funding terms and broker interest (carry_model, interest)
    def _setup_funding(self):
        self.carry_model = str(self._param("carry_model", "asym")).strip().lower()
        if self.carry_model not in CARRY_MODELS:
            raise ValueError(f"carry_model must be one of {CARRY_MODELS}")
        long_spread = float(self._param("long_spread", IB_LONG_SPREAD))
        cash_spread = float(self._param("cash_spread", IB_CASH_SPREAD))
        borrow_fee = float(self._param("borrow_fee", IB_BORROW_FEE))
        self.funding_terms = Funding(long_spread, cash_spread, borrow_fee)
        self.interest_mode = str(self._param("interest", "ibkr")).strip().lower()
        if self.interest_mode not in INTEREST_MODES:
            raise ValueError(f"interest must be one of {INTEREST_MODES}")
        self.interest = (IbkrInterest(long_spread, cash_spread, borrow_fee)
                         if self.interest_mode == "ibkr" else None)
        self._interest_date = None
        if self.carry_model == "asym":
            self.debug(f"Carry: asym, long rf + {long_spread:.2%}, short max(0, rf - {cash_spread:.2%})"
                       f" - {borrow_fee:.2%} (funding_spread not used)")
        else:
            self.debug(f"Carry: sym, rf + {self.funding_spread:.2%} both sides")
        self.debug(f"Interest: {self.interest_mode}")

    def _carry_funding(self, rf):
        """Long-side funding rate the carry rule uses (for logs and the chart)."""
        if self.carry_model == "asym":
            return self.funding_terms.long_cost(rf)
        return rf + self.funding_spread

    def _accrue_interest(self, rf):
        """Book IB interest for the calendar days since the last call (interest=ibkr)."""
        today = self.time.date()
        if self.interest is None or self.is_warming_up:
            self._interest_date = today
            return
        last, self._interest_date = self._interest_date, today
        if last is None or rf is None:
            return
        days = (today - last).days
        cash = float(self.portfolio.cash)
        short_value = sum(-float(h.holdings_value) for h in self.portfolio.values() if h.quantity < 0)
        nav = float(self.portfolio.total_portfolio_value)
        amount = self.interest.accrue(cash, short_value, nav, rf, days)
        if amount:
            try:
                self.portfolio.cash_book[self.account_currency].add_amount(amount)
            except Exception:
                self.portfolio.set_cash(cash + amount)
        if today.weekday() == 4:
            t = self.interest.totals
            self.plot("Interest (cumulative $)", "Margin loan", t["margin"])
            self.plot("Interest (cumulative $)", "Cash credit", t["credit"])
            self.plot("Interest (cumulative $)", "Borrow fee", t["borrow"])

    def _interest_stats(self):
        self.set_runtime_statistic("Carry model", self.carry_model)
        if self.interest is not None:
            t = self.interest.totals
            self.set_runtime_statistic("Interest: margin loan", f"{t['margin']:,.0f}")
            self.set_runtime_statistic("Interest: cash credit", f"{t['credit']:,.0f}")
            self.set_runtime_statistic("Interest: borrow fee", f"{t['borrow']:,.0f}")
            self.set_runtime_statistic("Interest: net", f"{sum(t.values()):,.0f}")
        else:
            self.set_runtime_statistic("Interest", "none")

    def on_order_event(self, event: OrderEvent):
        if event.status == OrderStatus.FILLED:
            self.log(f"{self.time:%Y-%m-%d} FILL {event.symbol.value} {event.fill_quantity:+.0f} @ {event.fill_price:.2f}")

    def on_end_of_algorithm(self):
        self._interest_stats()
        if self.overlay is not None:
            self.set_runtime_statistic("Overlay avg multiplier",
                                       f"{self._ov_sum / self._ov_n:.3f}" if self._ov_n else "n/a")
            n = max(self.overlay.days, 1)
            for key, label in (("risk", "estimated"), ("corr", "correlation"), ("jump", "jump")):
                self.set_runtime_statistic(f"Overlay binds ({label})",
                                           f"{self.overlay.binding_days[key] / n:.1%}")
        else:
            self.set_runtime_statistic("Overlay", "off")
        self.set_runtime_statistic("Opens", str(self.counts["open"]))
        self.set_runtime_statistic("Flips", str(self.counts["flip"]))
        self.set_runtime_statistic("Adjusts", str(self.counts["adjust"]))
        self.set_runtime_statistic("Resizes skipped (< min_trade)",
                                   str(sum(s.skipped for s in self.systems.values())))
        if self._fc_n:
            self.set_runtime_statistic("Avg |forecast|", f"{self._fc_sum / self._fc_n:.1f}")
            self.set_runtime_statistic("Forecast capped", f"{self._fc_capped / self._fc_n:.1%}")
        pct = self.capped_days / self.trading_days if self.trading_days else 0
        self.set_runtime_statistic("Days leverage-capped", f"{pct:.0%}")
        if self._rf is not None:
            self.set_runtime_statistic("Risk-free rate", f"{self._rf:.2%} ({self._rf_source})")
            self.set_runtime_statistic("Carry funding", f"{self._carry_funding(self._rf):.2%}")
        for symbol, sys in self.systems.items():
            c = sys.carry_rule
            carry = f"{c.carry():+.2%}" if c is not None and c.ready else "n/a"
            self.log(f"END {symbol.value}: forecast {sys.combined_forecast():+.1f}, carry {carry}, "
                     f"shares {self.portfolio[symbol].quantity:+.0f}")


class SeriesRiskFreeModel:
    """Risk-free model for QC's statistics backed by the algorithm's rf_source series
    (LEAN IRiskFreeInterestRateModel, duck-typed). Returns an annual rate as a decimal."""

    def __init__(self, algorithm):
        self.algorithm = algorithm

    def get_interest_rate(self, date):
        try:
            when = datetime(date.year, date.month, date.day)
        except AttributeError:       # a .NET DateTime
            when = datetime(date.Year, date.Month, date.Day)
        return float(self.algorithm._series_rate(when))

    GetInterestRate = get_interest_rate
