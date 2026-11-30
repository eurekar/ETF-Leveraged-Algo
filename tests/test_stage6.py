"""Offline checks for Stage 6 (portfolio risk overlay). Run: python -m pytest tests"""
import math
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "carver_lib"))
from overlay import RiskOverlay, portfolio_risk, _corr_matrix, RISK_LIMIT_X, CORR_LIMIT_X  # noqa: E402


def _feed(ov, names, days, corr_with_first=0.0, vol=0.01, seed=1):
    """Random daily prices; every ETF = rho x common + sqrt(1-rho^2) x own noise."""
    rng = random.Random(seed)
    px = {n: 100.0 for n in names}
    for _ in range(days):
        common = rng.gauss(0, 1)
        for n in names:
            z = corr_with_first * common + math.sqrt(1 - corr_with_first ** 2) * rng.gauss(0, 1)
            px[n] *= 1 + vol * z
            ov.update(n, px[n], vol * 16)
        ov.end_of_day(set(names))


def test_portfolio_risk_formula():
    v = [0.1, 0.1]
    assert abs(portfolio_risk(v, [[1, 0], [0, 1]]) - math.sqrt(0.02)) < 1e-12
    assert abs(portfolio_risk(v, [[1, 1], [1, 1]]) - 0.2) < 1e-12
    assert abs(portfolio_risk([0.1, -0.1], [[1, 1], [1, 1]])) < 1e-12      # perfect hedge
    c = _corr_matrix([[1, 2, 3, 4], [2, 4, 6, 8], [4, 3, 2, 1]])
    assert abs(c[0][1] - 1) < 1e-12 and abs(c[0][2] + 1) < 1e-12


def test_no_action_within_limits_or_before_history():
    names = list("abcdefghij")
    ov = RiskOverlay(names, target_risk=0.12)
    w = {n: 0.2 for n in names}
    r = {n: 0.16 for n in names}
    assert ov.multiplier(w, r) == 1.0          # no return history yet: only correlation risk
    _feed(ov, names, 200, corr_with_first=0.0)
    # uncorrelated: estimated risk = sqrt(10) x 0.032 = 10% < 18%; correlation risk 32% < 39%
    assert ov.multiplier(w, r) == 1.0
    assert ov.last["binding"] is None


def test_correlated_portfolio_is_scaled_to_the_limit():
    names = list("abcdefghij")
    ov = RiskOverlay(names, target_risk=0.12)
    _feed(ov, names, 200, corr_with_first=0.9)
    w = {n: 0.2 for n in names}
    r = {n: 0.16 for n in names}
    m = ov.multiplier(w, r)
    est = ov.last["risk"]
    assert est > RISK_LIMIT_X * 0.12                  # ~ 0.32 x sqrt(0.81 + 0.19/10)
    assert abs(m - RISK_LIMIT_X * 0.12 / est) < 1e-12
    assert ov.last["binding"] == "risk"
    # after scaling, the estimated risk sits exactly on the limit
    scaled = ov.measures({n: x * m for n, x in w.items()}, r)
    assert abs(scaled["risk"] - RISK_LIMIT_X * 0.12) < 1e-9


def test_long_short_hedge_is_not_cut():
    names = ["a", "b"]
    ov = RiskOverlay(names, target_risk=0.12, corr_limit_x=0)
    _feed(ov, names, 200, corr_with_first=0.95)
    big = {"a": 1.0, "b": -1.0}
    r = {"a": 0.16, "b": 0.16}
    assert ov.multiplier(big, r) == 1.0             # long a, short b: offsetting
    assert ov.multiplier({"a": 1.0, "b": 1.0}, r) < 1.0


def test_correlation_risk_limit():
    ov = RiskOverlay(["a", "b"], target_risk=0.12, risk_limit_x=0)
    m = ov.multiplier({"a": 2.0, "b": -2.0}, {"a": 0.15, "b": 0.15})    # sum |v| = 0.6
    assert abs(m - CORR_LIMIT_X * 0.12 / 0.6) < 1e-12
    assert ov.last["binding"] == "corr"


def test_limits_off():
    names = list("abc")
    ov = RiskOverlay(names, risk_limit_x=0, corr_limit_x=0, jump_limit_x=0)
    _feed(ov, names, 100, corr_with_first=0.99)
    assert ov.multiplier({n: 5.0 for n in names}, {n: 0.3 for n in names}) == 1.0


def test_jump_uses_high_percentile_risk():
    names = ["a"]
    ov = RiskOverlay(names, target_risk=0.12, risk_limit_x=0, corr_limit_x=0, jump_limit_x=3.5)
    px = 100.0
    for i in range(300):
        px *= 1.001 if i % 2 else 0.999
        ov.update("a", px, 0.60 if i < 10 else 0.10)      # a few very risky days early on
        ov.end_of_day({"a"})
    m = ov.measures({"a": 1.0}, {"a": 0.10})
    assert m["jump"] > 5 * m["risk"]                         # 99th percentile risk = 60%
    assert ov.multiplier({"a": 1.0}, {"a": 0.10}) < 1.0      # 0.60 > 0.42
