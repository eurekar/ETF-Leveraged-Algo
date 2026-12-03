"""Offline checks for Stage 6 (wider universe, trend-only ETFs). Run: python -m pytest tests"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "carver_lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from forecast import ForecastSystem, cap                     # noqa: E402
from rules import DEFAULT_RULES, Funding                     # noqa: E402
from test_stage3 import DATES, PX                           # noqa: E402

TREND = ",".join(r for r in DEFAULT_RULES.split(",") if r != "carry")


def _feed(sys_, prices, rf=0.04):
    for d, p in zip(DATES, prices):
        sys_.add_close(p, d, rf)


def test_trend_only_system_has_no_carry_and_gets_ready():
    s = ForecastSystem(rules_spec=TREND, carry_model="asym", funding=Funding(), fdm=1.2)
    assert s.carry_rule is None and "carry" not in s.weights
    assert abs(sum(s.weights.values()) - 1.0) < 1e-9                 # trend weights renormalised
    _feed(s, PX)
    assert s.ready


def test_trend_only_forecast_uses_its_own_fdm():
    prices = PX
    a = ForecastSystem(rules_spec=TREND, fdm=1.2)
    b = ForecastSystem(rules_spec=TREND, fdm=1.0)
    _feed(a, prices)
    _feed(b, prices)
    fa, fb = a.combined_forecast(), b.combined_forecast()
    assert fb != 0
    assert abs(fa - cap(1.2 * fb)) < 1e-9


def test_full_rule_set_unchanged():
    s = ForecastSystem(rules_spec=DEFAULT_RULES, carry_model="asym", funding=Funding())
    assert s.carry_rule is not None and abs(s.weights["carry"] - 0.4) < 1e-9
