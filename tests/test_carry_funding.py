"""Asymmetric carry (carry_model=asym) and broker interest (interest=ibkr). Run: python -m pytest tests"""
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "carver_lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rules import Carry, Funding, build_rules                       # noqa: E402
from interest import IbkrInterest                                   # noqa: E402
from forecast import ForecastSystem, FORECAST_SCALARS               # noqa: E402
from combine import MultiRuleSystem                                 # noqa: E402
from test_stage3 import DATES, PX                                   # noqa: E402

D0 = date(2010, 1, 1)


def carry_with_yield(y, rf, model="asym", spread=0.0, risk=0.10):
    """A carry rule after a year of quarterly payments adding up to y."""
    c = Carry(funding_spread=spread, carry_model=model)
    for day in range(0, 400):
        if day % 91 == 0 and day > 0:
            c.add_distribution(D0 + timedelta(days=day), 100.0 * y / 4, 100.0)
        c.update(D0 + timedelta(days=day), rf, risk)
    assert c.ready
    return c


def close(a, b):
    return abs(a - b) < 1e-12


def test_funding_terms():
    f = Funding()                         # IB defaults: +1.5%, -0.5% floored, 0.25% borrow
    assert close(f.long_cost(0.04), 0.055)
    assert close(f.long_cost(-0.01), 0.015)            # negative benchmark counts as 0
    assert close(f.short_credit(0.04), 0.0325)
    assert close(f.short_credit(0.002), -0.0025)       # credit floored at 0, borrow fee still paid


def test_asym_long_short_and_dead_zone():
    rf = 0.04          # long cost 5.5%, short credit 3.25%
    hi = carry_with_yield(0.07, rf)
    assert close(hi.carry(), 0.015) and hi.vote() == 1
    lo = carry_with_yield(0.02, rf)
    assert close(lo.carry(), -0.0125) and lo.vote() == -1
    mid = carry_with_yield(0.045, rf)                  # between 3.25% and 5.5%: no opinion
    assert mid.carry() == 0.0 and mid.vote() == 0 and mid.raw() == 0.0
    gold = carry_with_yield(0.0, 0.002)                # zero rates: shorting gold earns nothing
    assert gold.carry() == 0.0 and gold.vote() == 0
    gold_hi = carry_with_yield(0.0, 0.05)
    assert close(gold_hi.carry(), -0.0425)


def test_sym_unchanged():
    old = carry_with_yield(0.045, 0.04, model="sym", spread=0.01)
    assert close(old.carry(), 0.045 - 0.05) and old.vote() == -1
    default = Carry()
    assert default.carry_model == "sym"


def test_sym_default_systems_match_explicit_sym():
    a, b = MultiRuleSystem(), MultiRuleSystem(carry_model="sym", funding=Funding())
    for i, c in enumerate(PX[:600]):
        a.add_close(c, DATES[i], 0.02)
        b.add_close(c, DATES[i], 0.02)
        assert a.signal() == b.signal()
    assert build_rules("carry", carry_model="asym")["carry"][1].carry_model == "asym"


def test_forecast_scalar_by_carry_model():
    assert ForecastSystem().scalars["carry"] == FORECAST_SCALARS["carry"] == 60.0
    assert ForecastSystem(carry_model="asym").scalars["carry"] == FORECAST_SCALARS["carry_asym"]
    assert ForecastSystem(carry_model="asym", carry_scalar=30).scalars["carry"] == 30.0


def test_margin_interest_tiers():
    ib = IbkrInterest()
    assert close(ib.loan_rate(50_000, 0.04), 0.055)
    blended = (100_000 * 0.055 + 50_000 * 0.05) / 150_000
    assert close(ib.loan_rate(150_000, 0.04), blended)
    amt = ib.accrue(cash=-150_000, short_value=0, nav=100_000, bm=0.04, days=1)
    assert close(amt, -150_000 * blended / 360)


def test_credit_interest_and_borrow_fee():
    ib = IbkrInterest()
    assert close(ib.accrue(50_000, 0, 100_000, 0.04, 1), 40_000 * 0.035 / 360)
    assert close(ib.accrue(50_000, 0, 50_000, 0.04, 1), 40_000 * 0.035 * 0.5 / 360)   # small NAV
    assert ib.accrue(50_000, 0, 100_000, 0.003, 1) == 0.0                              # floor at 0
    # short 80k with 100k equity: cash 180k earns credit, borrow fee on 80k; 3 days (weekend)
    amt = ib.accrue(180_000, 80_000, 100_000, 0.04, 3)
    assert close(amt, (170_000 * 0.035 - 80_000 * 0.0025) * 3 / 360)
    assert ib.totals["borrow"] < 0 and ib.totals["credit"] > 0
    assert ib.accrue(-1_000, 0, 100_000, 0.04, 0) == 0.0
