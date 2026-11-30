# region imports
import math
from collections import deque
# endregion
"""
Stage 6: portfolio risk overlay (Carver, "Advanced Futures Trading Strategies", the risk
overlay strategy). Pure Python, no LEAN imports, tested offline (tests/test_stage6.py).

Stages 2 to 5 size each ETF on its own and assume the ten bets are diversified (IDM 2.0).
When they all point the same way on the same macro factor (Oct 2022: ten shorts, one rates
factor), the portfolio carries far more risk than the 12% target. The overlay measures the
risk of the whole target portfolio every day and, if it is too high, scales every target by
one factor, the same way the leverage cap does. It never looks at P&L or drawdown.

Every day, with w_i = target notional_i / equity (signed) and s_i = instrument risk (annual):

    estimated risk     sqrt(v' C v),  v_i = w_i s_i,  C = correlation of daily returns over
                       the last `corr_window` days
    jump risk          same, but s_i = the 99th percentile of the ETF's own instrument risk
                       seen so far (how risky it gets in a bad month)
    correlation risk   sum |v_i|  (every correlation set to +/-1 in the worst direction)

    multiplier = min(1, max_risk / estimated, max_jump / jump, max_corr / correlation)

Limits are Carver's, scaled from his 20% risk target to ours (target_risk):
    estimated risk   30% at 20% target  -> 1.5  x target  (18% at 12%)
    correlation risk 65% at 20% target  -> 3.25 x target  (39%)
    jump risk        70% at 20% target  -> 3.5  x target  (42%), OFF by default (0), see below
(His fourth limit, leverage, is already the max_leverage cap.) They are fixed from the book,
never tuned on backtests. A limit of 0 (or None) switches that measure off.

Why jump risk is off by default: on these ETFs the 99th percentile of each ETF's risk comes from
2008, several times its normal level (bond and currency ETFs most of all, which are also the
biggest positions). The jump limit then binds on most days, mainly in calm years (2017: targets
cut by 60%), so it works as a lower risk target based on long-run vol, not as the rare backstop
the book describes. That is a different change from the correlation-aware overlay tested here.
jump_limit_x=3.5 runs it.
"""

RISK_LIMIT_X = 1.5        # x target risk, estimated portfolio risk
CORR_LIMIT_X = 3.25       # x target risk, correlation-shock risk
JUMP_LIMIT_X = 0.0        # off; Carver's value is 3.5 x target (jump risk, 99th percentile vols)
BOOK_JUMP_LIMIT_X = 3.5
CORR_WINDOW = 125         # days of daily returns for the correlation matrix (about 6 months)
JUMP_PERCENTILE = 0.99
MIN_HISTORY = 60          # days of returns before the overlay acts


def _corr_matrix(series):
    """Pearson correlation of equal-length return lists; 0 where a variance is 0."""
    n = len(series)
    m = len(series[0]) if n else 0
    means = [sum(s) / m for s in series]
    dev = [[x - mu for x in s] for s, mu in zip(series, means)]
    ss = [math.sqrt(sum(x * x for x in d)) for d in dev]
    c = [[0.0] * n for _ in range(n)]
    for i in range(n):
        c[i][i] = 1.0
        for j in range(i + 1, n):
            if ss[i] > 0 and ss[j] > 0:
                r = sum(a * b for a, b in zip(dev[i], dev[j])) / (ss[i] * ss[j])
                c[i][j] = c[j][i] = max(-1.0, min(1.0, r))
    return c


def portfolio_risk(v, corr):
    s = 0.0
    for i, a in enumerate(v):
        for j, b in enumerate(v):
            s += a * b * corr[i][j]
    return math.sqrt(max(s, 0.0))


class _Percentile:
    """Running percentile of a growing list (kept sorted)."""

    def __init__(self, q):
        self.q = q
        self.values = []

    def add(self, x):
        import bisect
        bisect.insort(self.values, x)

    def value(self):
        if not self.values:
            return None
        k = min(len(self.values) - 1, int(math.ceil(self.q * len(self.values))) - 1)
        return self.values[max(k, 0)]


class RiskOverlay:
    """One per portfolio. Feed it every ETF's close and risk each day (update), then ask for the
    multiplier for today's targets (multiplier)."""

    def __init__(self, names, target_risk=0.12, risk_limit_x=RISK_LIMIT_X,
                 jump_limit_x=JUMP_LIMIT_X, corr_limit_x=CORR_LIMIT_X,
                 corr_window=CORR_WINDOW, jump_percentile=JUMP_PERCENTILE,
                 min_history=MIN_HISTORY):
        self.names = list(names)
        self.max_risk = (risk_limit_x or 0) * target_risk
        self.max_jump = (jump_limit_x or 0) * target_risk
        self.max_corr = (corr_limit_x or 0) * target_risk
        self.min_history = int(min_history)
        self.returns = {n: deque(maxlen=int(corr_window)) for n in self.names}
        self._last = {n: None for n in self.names}
        self._jump = {n: _Percentile(jump_percentile) for n in self.names}
        self.last = {}            # measures from the last multiplier() call, for logs/charts
        self.binding_days = {"risk": 0, "jump": 0, "corr": 0}
        self.days = 0

    def update(self, name, close, risk=None):
        """Today's close for one ETF (and its instrument risk, for the jump percentile).
        Call once a day per ETF that has a bar; ETFs without a bar get a 0 return."""
        prev = self._last[name]
        self._last[name] = close
        if prev and close:
            self.returns[name].append(close / prev - 1.0)
        if risk:
            self._jump[name].add(risk)

    def end_of_day(self, have_bar):
        """Pad ETFs with no bar today with a 0 return so the return windows stay aligned."""
        for n in self.names:
            if n not in have_bar and self._last[n] is not None:
                self.returns[n].append(0.0)

    def measures(self, weights, risks):
        """{'risk', 'jump', 'corr'} annual risk of the portfolio with these signed weights
        (notional / equity) and instrument risks. ETFs missing from weights count as 0."""
        names = [n for n in self.names if weights.get(n) and risks.get(n)]
        if not names:
            return {"risk": 0.0, "jump": 0.0, "corr": 0.0}
        v = [weights[n] * risks[n] for n in names]
        corr_risk = sum(abs(x) for x in v)
        m = min(len(self.returns[n]) for n in names)
        if m < self.min_history:
            return {"risk": None, "jump": None, "corr": corr_risk}
        corr = _corr_matrix([list(self.returns[n])[-m:] for n in names])
        jv = []
        for n, x in zip(names, v):
            pj = self._jump[n].value()
            jv.append(weights[n] * max(pj or risks[n], risks[n]))
        return {"risk": portfolio_risk(v, corr), "jump": portfolio_risk(jv, corr),
                "corr": corr_risk}

    def multiplier(self, weights, risks):
        """Scale factor in (0, 1] for every target today."""
        m = self.measures(weights, risks)
        self.days += 1
        factor, binding = 1.0, None
        for key, limit in (("risk", self.max_risk), ("jump", self.max_jump), ("corr", self.max_corr)):
            x = m.get(key)
            if limit > 0 and x and x > limit and limit / x < factor:
                factor, binding = limit / x, key
        if binding:
            self.binding_days[binding] += 1
        self.last = dict(m, multiplier=factor, binding=binding)
        return factor
