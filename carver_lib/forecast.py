# region imports
import math
from buffer import ContinuousSystem, DEFAULT_BUFFER, average_position, buffered_trade
from rules import DEFAULT_RULES
from starter_core import TRADING_DAYS_SQRT as _SQRT
# endregion
"""
Stage 5: non-binary forecasts ("Leveraged Trading", forecast scaling, capping and the
forecast diversification multiplier).

For each rule, every day:

    raw forecast    mac       (fast MA - slow MA) / daily price risk
                              daily price risk = price x annual instrument risk / 16
                    breakout  smoothed (close - mid of range) / range        (already unitless)
                    carry     (distribution yield - funding) / annual instrument risk
    forecast        raw x forecast scalar, capped at +/-20
                    scalars set so the average absolute forecast is about 10

Combined, per ETF:

    combined = FDM x sum(w_i x forecast_i) / sum(w_i)      over ready rules, capped at +/-20
    target   = combined / 10 x average position           (Stage 4's average position)

Everything else is Stage 4: daily re-sizing, buffer of buffer_fraction x average position
(trade to the nearest edge when outside it), portfolio leverage cap, IDM.

Scalars and FDM are fixed numbers, estimated once (research/forecast_scalars.py, pooled
over the ten ETFs) or taken from Carver's books. They are not fitted to returns, and must
not be re-estimated after looking at backtest results.

forecast_mode = "binary" sets every forecast to +/-10 (sign of the Stage 3 vote) and uses
Stage 4's order logic exactly, so Stage 5 with binary forecasts reproduces Stage 4: the
regression check.
"""

FORECAST_CAP = 20.0
AVG_FORECAST = 10.0

# Forecast scalars, fixed. Estimated once (2026-11-30) from pooled daily data 2007-2025 for the
# ten ETFs with research/forecast_scalars.py (scalar = 10 / pooled mean |raw forecast|), rounded:
#   mac sma     5.10 3.56 2.42 1.62 estimated  -> 5.1 3.6 2.4 1.6   (no published value for SMAs)
#   breakout    36.6 36.8 37.1 38.1 estimated  -> 37 for all four    (this repo's breakout formula)
#   carry       61.8 estimated (34 to 134 across ETFs)            -> 60
#   mac ewma    Carver's published EWMAC scalars (Systematic Trading), for ma_type=ewma only;
#               our pooled estimate is 6.5 4.5 3.0 2.1, about 20% higher.
# Carver's carry scalar is 30, set for futures, where carry / risk is larger. On these ETFs, with
# funding at T-bill + 1%, 30 gives an average |carry forecast| of 4.8, not 10, so carry would
# get about half its 40% weight. Stage 5 uses the ETF estimate, 60; carry_scalar=30 runs the book value.
# carry_model=asym (IB long / short terms, a dead zone where carry is 0): re-estimated the same way
# (2026-11-30, same data, approximate T-bill table): 142.1 (96 to 401 across ETFs) -> 140. Carry is 0 on
# 41% of days, so the non-zero forecasts are larger (mean |f| 11.8) and 18% hit the cap; mean |f| over
# all days is 6.9 after the cap. Scale only, not fitted to returns; do not re-estimate after a backtest.
FORECAST_SCALARS = {
    "sma": {
        "mac8_32": 5.1, "mac16_64": 3.6, "mac32_128": 2.4, "mac64_256": 1.6,
    },
    "ewma": {
        "mac8_32": 5.3, "mac16_64": 3.75, "mac32_128": 2.65, "mac64_256": 1.87,
    },
    "breakout": {
        "breakout40": 37.0, "breakout80": 37.0, "breakout160": 37.0, "breakout320": 37.0,
    },
    "carry": 60.0,
    "carry_asym": 140.0,
}
BOOK_CARRY_SCALAR = 30.0

# Forecast diversification multiplier, one for all ETFs: 1 / sqrt(w' rho w) with the 30/30/40
# weights and the pooled correlation of capped forecasts (research/forecast_scalars.py):
# estimate 1.48 (per ETF 1.35 to 1.59), rounded to 1.5. Capped at 2.5.
DEFAULT_FDM = 1.5
FDM_CAP = 2.5

# Minimum trade size for buffer adjustments, in dollars. Set from the fee schedule, not from
# backtests (stage5_forecasts/README.md, "Minimum trade size"):
#   IB fixed pricing (QC's InteractiveBrokersFeeModel): $0.005 per share, minimum $1 per order.
#   Proportional cost of trading these ETFs: commission 0.5 bp at a $100 share price plus a
#   half-spread of about 1 to 2 bp, so roughly 2 bp of the trade.
#   The $1 minimum should cost no more than that proportional cost: $1 / X <= 2 bp -> X = $5,000.
# Opens and flips always trade. In dollars, not a fraction of equity, so a bigger account trades
# relatively smaller resizes, as its fixed cost per order is relatively smaller.
MIN_ORDER_FEE = 1.0
PROPORTIONAL_COST = 0.0002
DEFAULT_MIN_TRADE = MIN_ORDER_FEE / PROPORTIONAL_COST      # $5,000


def cap(x, limit=FORECAST_CAP):
    return max(-limit, min(limit, x))


def fdm_from_correlation(weights, corr, max_fdm=FDM_CAP):
    """1 / sqrt(w' rho w), negative correlations floored at 0 (as Carver does), capped."""
    names = list(weights)
    total = sum(weights.values())
    w = [weights[n] / total for n in names]
    s = 0.0
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            rho = 1.0 if i == j else max(0.0, corr[a][b])
            s += w[i] * w[j] * rho
    return min(max_fdm, 1.0 / math.sqrt(s)) if s > 0 else max_fdm


def scalar_for(name, family, ma_type="sma", scalars=None, carry_model="sym"):
    sc = FORECAST_SCALARS if scalars is None else scalars
    if family == "carry":
        return sc["carry_asym"] if carry_model == "asym" and "carry_asym" in sc else sc["carry"]
    if family == "mac":
        table = sc["ewma" if ma_type == "ewma" else "sma"]
    else:
        table = sc["breakout"]
    if name not in table:
        raise ValueError(f"No forecast scalar for '{name}' ({family}, {ma_type}); "
                         f"estimate one with research/forecast_scalars.py and add it")
    return table[name]


def raw_forecast(family, rule, price, annual_risk):
    """Unscaled forecast, or None if the rule or the risk estimate is not ready."""
    if not rule.ready:
        return None
    if family == "mac":
        if not annual_risk or not price:
            return None
        return rule.raw() / (price * annual_risk / _SQRT)
    return rule.raw()   # breakout: unitless; carry: carry / annual risk


class ForecastSystem(ContinuousSystem):
    """Stage 4 position management, sized by a scaled, capped, combined forecast."""

    def __init__(self, rules_spec=DEFAULT_RULES, family_weights=None, ma_type="sma",
                 funding_spread=0.0, risk_window=25, allow_short=True,
                 buffer_fraction=DEFAULT_BUFFER, fdm=DEFAULT_FDM, forecast_mode="scaled",
                 scalars=None, carry_scalar=None, min_trade=0.0, carry_model="sym", funding=None):
        super().__init__(rules_spec=rules_spec, family_weights=family_weights, ma_type=ma_type,
                         funding_spread=funding_spread, risk_window=risk_window,
                         allow_short=allow_short, buffer_fraction=buffer_fraction,
                         resize="daily", wait_for_flip=False,
                         carry_model=carry_model, funding=funding)
        if forecast_mode not in ("scaled", "binary"):
            raise ValueError("forecast_mode must be 'scaled' or 'binary'")
        self.forecast_mode = forecast_mode
        self.fdm = float(fdm)
        self.ma_type = ma_type.lower()
        self.carry_model = carry_model
        self.scalars = {name: scalar_for(name, fam, self.ma_type, scalars, carry_model)
                        for name, (fam, _) in self.rules.items()}
        if carry_scalar is not None and "carry" in self.scalars:
            self.scalars["carry"] = float(carry_scalar)
        self.min_trade = float(min_trade or 0.0)
        self.skipped = 0          # resizes skipped as smaller than min_trade
        self._last_price = None

    def add_close(self, close, date=None, risk_free_rate=None):
        super().add_close(close, date, risk_free_rate)
        self._last_price = close

    # ---------- forecasts ----------
    def forecasts(self, price=None):
        """{name: capped scaled forecast or None}."""
        price = self._last_price if price is None else price
        risk = self.instrument_risk()
        out = {}
        for name, (fam, r) in self.rules.items():
            raw = raw_forecast(fam, r, price, risk)
            out[name] = None if raw is None else cap(raw * self.scalars[name])
        return out

    def combined_forecast(self, price=None):
        """FDM x weighted average of the ready rules' forecasts, capped at +/-20."""
        if not self.ready:
            return 0.0
        if self.forecast_mode == "binary":
            return AVG_FORECAST * self.direction()
        num = den = 0.0
        for name, f in self.forecasts(price).items():
            if f is not None:
                w = self.weights[name]
                num += w * f
                den += w
        if den <= 0:
            return 0.0
        fc = cap(self.fdm * num / den)
        if fc < 0 and not self.allow_short:
            return 0.0
        return fc

    # ---------- position ----------
    def target(self, equity, target_risk, price, weight=1.0, idm=1.0):
        """(combined forecast, target shares, average position shares), before any leverage cap."""
        avg = average_position(equity, target_risk, self.instrument_risk(), price, weight, idm)
        fc = self.combined_forecast(price)
        return fc, fc / AVG_FORECAST * avg, avg

    def order_for(self, current, forecast, target, avg_position, price=None):
        """(shares to trade, reason: 'open', 'flip', 'adjust' or '').

        scaled: pure buffer, as in the book. Outside target +/- buffer, trade to the nearest edge,
                whatever the sign; 'open' / 'flip' just label trades that start a position or
                change its sign.
        binary: Stage 4's rule (flat or opposite sign -> straight to target), for the regression check.

        min_trade: an 'adjust' worth less than min_trade dollars (at price) is skipped. The position
        then stays outside the buffer until the gap to the edge is worth min_trade. Opens and flips
        always trade.
        """
        if self.forecast_mode == "binary":
            d = (forecast > 0) - (forecast < 0)
            trade, reason = buffered_trade(current, target, avg_position, self.buffer_fraction, d)
        else:
            trade, _ = buffered_trade(current, target, avg_position, self.buffer_fraction, 0)
            if trade == 0:
                return 0, ""
            new = current + trade
            before, after = (current > 0) - (current < 0), (new > 0) - (new < 0)
            if after != 0 and before == 0:
                reason = "open"
            elif after != 0 and before != after:
                reason = "flip"
            else:
                reason = "adjust"
        price = self._last_price if price is None else price
        if reason == "adjust" and self.min_trade > 0 and price and abs(trade) * price < self.min_trade:
            self.skipped += 1
            return 0, ""
        return trade, reason
