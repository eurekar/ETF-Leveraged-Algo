"""Offline checks for Stage 5 (scaled, capped forecasts and FDM). Run: python -m pytest tests"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "carver_lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from buffer import ContinuousSystem, buffer_edges                                  # noqa: E402
from forecast import (ForecastSystem, fdm_from_correlation, cap, raw_forecast,     # noqa: E402
                      FORECAST_CAP, DEFAULT_FDM)
from rules import MovingAverageCrossover                                           # noqa: E402
from test_stage3 import DATES, synthetic_prices                                    # noqa: E402
from test_stage4 import simulate                                                   # noqa: E402


def test_cap_and_fdm():
    assert cap(25) == 20 and cap(-25) == -20 and cap(7) == 7
    one = {"a": {"a": 1, "b": 1}, "b": {"a": 1, "b": 1}}
    zero = {"a": {"a": 1, "b": 0}, "b": {"a": 0, "b": 1}}
    neg = {"a": {"a": 1, "b": -0.5}, "b": {"a": -0.5, "b": 1}}
    w = {"a": 0.5, "b": 0.5}
    assert abs(fdm_from_correlation(w, one) - 1.0) < 1e-12
    assert abs(fdm_from_correlation(w, zero) - math.sqrt(2)) < 1e-12
    assert abs(fdm_from_correlation(w, neg) - math.sqrt(2)) < 1e-12      # negatives floored at 0
    many = {k: {j: (1.0 if j == k else 0.0) for j in "abcdefghij"} for k in "abcdefghij"}
    assert fdm_from_correlation({k: 0.1 for k in many}, many) == 2.5     # sqrt(10) capped
    assert 1.0 <= DEFAULT_FDM <= 2.5


def test_mac_raw_forecast_is_risk_adjusted():
    r = MovingAverageCrossover(16, 64)
    for c in synthetic_prices(1):
        r.update(float(c))
    price, risk = 100.0, 0.16
    assert abs(raw_forecast("mac", r, price, risk) - r.raw() / 1.0) < 1e-12   # daily price risk = 1.0


def test_forecasts_capped_and_scaled():
    s = ForecastSystem()
    seen = []
    for i, c in enumerate(synthetic_prices(2)):
        s.add_close(float(c), DATES[i], 0.02)
        if s.ready:
            fc = s.combined_forecast()
            assert -FORECAST_CAP <= fc <= FORECAST_CAP
            for v in s.forecasts().values():
                assert v is None or -FORECAST_CAP <= v <= FORECAST_CAP
            seen.append(fc)
    assert seen and len({round(x, 3) for x in seen}) > 100              # continuous, not +/-10
    assert 3 < sum(abs(x) for x in seen) / len(seen) < 20


def test_binary_mode_reproduces_stage4():
    """Regression: forecast_mode=binary must trade exactly like Stage 4 with the same buffer."""
    for seed in range(3):
        px = synthetic_prices(seed)
        for buf in (0.1, 0.2):
            s4, _ = simulate(ContinuousSystem(buffer_fraction=buf), px)
            s5, _ = simulate(ForecastSystem(buffer_fraction=buf, forecast_mode="binary"), px)
            assert [(i, p, r) for i, _, p, r in s4] == [(i, p, r) for i, _, p, r in s5]
            assert s4


def test_scaled_position_tracks_forecast_within_buffer():
    for seed in range(3):
        s = ForecastSystem(buffer_fraction=0.2)
        trades, path = simulate(s, synthetic_prices(seed))
        assert trades
        for p in path:
            if p is None:
                continue
            fc, pos, target, avg = p
            assert abs(target - fc / 10 * avg) < 1e-6
            lo, hi = buffer_edges(target, avg, 0.2)
            assert lo - 1 <= pos <= hi + 1


def test_order_labels():
    s = ForecastSystem(buffer_fraction=0.1)
    assert s.order_for(0, 10, 1000, 1000) == (900, "open")         # flat -> lower edge
    assert s.order_for(0, 0.5, 50, 1000) == (0, "")                # weak forecast stays flat
    assert s.order_for(500, -10, -1000, 1000) == (-1400, "flip")   # to the upper edge -900
    assert s.order_for(800, 10, 1000, 1000) == (100, "adjust")
    assert s.order_for(150, 0, 0, 1000) == (-50, "adjust")         # trims to the buffer, not to 0


def test_carry_scalar_override_and_no_shorts():
    assert ForecastSystem(carry_scalar=30).scalars["carry"] == 30
    s = ForecastSystem(allow_short=False)
    _, path = simulate(s, synthetic_prices(0))
    assert all(p[1] >= 0 for p in path if p is not None)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
