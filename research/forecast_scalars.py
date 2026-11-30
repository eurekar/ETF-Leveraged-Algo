"""
Estimate Stage 5 forecast scalars and the FDM once, from pooled daily ETF data.

This is run once, before any Stage 5 backtest. The numbers it prints are rounded and
written into carver_lib/forecast.py by hand, then fixed. Scalars only set the scale of
each forecast (average |forecast| = 10); they use no returns, so they cannot fit the
backtest. Do not re-run this to chase a better Sharpe.

Input: one CSV per ETF in a folder, named <TICKER>.csv, with columns
  Date, Close, Adjusted_close       (EOD Historical Data / Yahoo style)
Adjusted_close drives the rules (QC's default adjusted prices). Distributions for carry are
recovered from the change in Adjusted_close / Close on each ex-date. Splits (factor change
over 30%) are ignored.

Funding for carry = 3-month T-bill + funding_spread. Pass --dtb3 path/to/DTB3.csv (FRED) for
the daily series; without it a coarse half-yearly table is used, which is enough for a scale
estimate.

Usage:
  python research/forecast_scalars.py --data path/to/csv_folder [--dtb3 DTB3.csv] \
      [--spread 0.01] [--ma-type sma] [--carry-model asym]

--carry-model asym prices carry with IB's long and short terms (rules.Funding); the carry scalar
it prints is the one for carry_model=asym ("carry_asym" in forecast.py).
"""
import argparse
import math
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "carver_lib"))
from forecast import ForecastSystem, raw_forecast, cap, fdm_from_correlation, AVG_FORECAST  # noqa: E402
from combine import DEFAULT_FAMILY_WEIGHTS                                                  # noqa: E402
from rules import DEFAULT_RULES                                                             # noqa: E402
from rates import StepRate, parse_fred_csv                                                  # noqa: E402
from rules import Funding, IB_LONG_SPREAD, IB_CASH_SPREAD, IB_BORROW_FEE                    # noqa: E402

UNIVERSE = ["SPY", "EFA", "EEM", "VNQ", "IEF", "TLT", "GLD", "DBC", "FXE", "FXY"]

# Approximate 3-month T-bill, percent, by half-year. Only used without --dtb3.
APPROX_TBILL = {
    (2006, 1): 4.7, (2006, 2): 4.9, (2007, 1): 4.9, (2007, 2): 3.9, (2008, 1): 1.6, (2008, 2): 0.8,
    (2016, 1): 0.3, (2016, 2): 0.4, (2017, 1): 0.8, (2017, 2): 1.2, (2018, 1): 1.7, (2018, 2): 2.2,
    (2019, 1): 2.4, (2019, 2): 1.8, (2020, 1): 0.6, (2020, 2): 0.1, (2021, 1): 0.03, (2021, 2): 0.05,
    (2022, 1): 0.6, (2022, 2): 3.0, (2023, 1): 4.9, (2023, 2): 5.3, (2024, 1): 5.2, (2024, 2): 4.7,
    (2025, 1): 4.3, (2025, 2): 4.0,
}


def approx_rate(d):
    return APPROX_TBILL.get((d.year, 1 if d.month <= 6 else 2), 0.1) / 100.0   # 2009-2015: ~0.1%


def load_etf(path):
    df = pd.read_csv(path, parse_dates=["Date"]).sort_values("Date")
    df = df[(df.Close > 0) & (df.Adjusted_close > 0)].reset_index(drop=True)
    factor = df.Adjusted_close / df.Close
    ratio = factor.shift(1) / factor          # = 1 - D / C_{t-1} on an ex-date
    div_yield = (1 - ratio).where((ratio < 0.999) & (ratio > 0.7), 0.0).fillna(0.0)
    return df.Date.dt.date.tolist(), df.Adjusted_close.tolist(), div_yield.tolist()


def raw_panel(tickers, folder, rate_fn, spread, ma_type, carry_model="sym", funding=None):
    """{ticker: DataFrame of raw forecasts per rule, indexed by date}."""
    out = {}
    for t in tickers:
        path = os.path.join(folder, f"{t}.csv")
        if not os.path.exists(path):
            print(f"  {t}: no file, skipped")
            continue
        dates, px, dy = load_etf(path)
        sysm = ForecastSystem(rules_spec=DEFAULT_RULES, ma_type=ma_type, funding_spread=spread,
                              carry_model=carry_model, funding=funding)
        rows, idx = [], []
        for i, (d, c) in enumerate(zip(dates, px)):
            if dy[i] > 0 and i > 0:
                sysm.add_distribution(d, dy[i] * px[i - 1], px[i - 1])
            sysm.add_close(c, d, rate_fn(d))
            if not sysm.ready:
                continue
            risk = sysm.instrument_risk()
            rows.append({n: raw_forecast(f, r, c, risk) for n, (f, r) in sysm.rules.items()})
            idx.append(d)
        out[t] = pd.DataFrame(rows, index=pd.to_datetime(idx), dtype=float)
        print(f"  {t}: {len(idx)} days from {idx[0]}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--dtb3")
    ap.add_argument("--spread", type=float, default=0.01)
    ap.add_argument("--ma-type", default="sma")
    ap.add_argument("--tickers", default=",".join(UNIVERSE))
    ap.add_argument("--carry-model", default="sym", choices=["sym", "asym"],
                    help="sym: funding = T-bill + --spread both ways; asym: IB long / short terms")
    ap.add_argument("--long-spread", type=float, default=IB_LONG_SPREAD)
    ap.add_argument("--cash-spread", type=float, default=IB_CASH_SPREAD)
    ap.add_argument("--borrow-fee", type=float, default=IB_BORROW_FEE)
    a = ap.parse_args(argv)

    if a.dtb3:
        series = StepRate(parse_fred_csv(open(a.dtb3).read()), lag_days=1, name="DTB3")
        rate_fn = lambda d: series.rate_at(d) or 0.0          # noqa: E731
    else:
        print("No --dtb3: using the approximate half-yearly T-bill table")
        rate_fn = approx_rate

    funding = Funding(a.long_spread, a.cash_spread, a.borrow_fee)
    if a.carry_model == "asym":
        print(f"Raw forecasts ({a.ma_type} MAs, asymmetric carry: long T-bill + {a.long_spread:.2%}, "
              f"short max(0, T-bill - {a.cash_spread:.2%}) - {a.borrow_fee:.2%}):")
    else:
        print(f"Raw forecasts ({a.ma_type} MAs, funding T-bill + {a.spread:.2%}):")
    panel = raw_panel([t.strip().upper() for t in a.tickers.split(",")], a.data, rate_fn, a.spread,
                      a.ma_type, a.carry_model, funding)
    pooled = pd.concat(panel.values())
    rules = list(pooled.columns)

    # ---- scalars: average absolute forecast = 10, pooled over ETFs ----
    mean_abs = pooled.abs().mean()
    by_etf = pd.DataFrame({t: df.abs().mean() for t, df in panel.items()})
    est = AVG_FORECAST / mean_abs
    print("\nScalar estimates (10 / pooled mean |raw|); range across ETFs in brackets:")
    for r in rules:
        lo, hi = (AVG_FORECAST / by_etf.loc[r]).min(), (AVG_FORECAST / by_etf.loc[r]).max()
        print(f"  {r:12s} {est[r]:7.2f}   [{lo:.2f} .. {hi:.2f}]")

    # ---- with the scalars in forecast.py: realised scale and FDM ----
    probe = ForecastSystem(rules_spec=DEFAULT_RULES, ma_type=a.ma_type, carry_model=a.carry_model)
    used = pd.Series(probe.scalars)
    capped = pooled.mul(used).clip(-20, 20)
    print("\nWith the fixed scalars in forecast.py:")
    print(f"  {'rule':12s} {'scalar':>7s} {'mean|f|':>8s} {'% capped':>9s}")
    for r in rules:
        f = pooled[r].dropna() * used[r]
        print(f"  {r:12s} {used[r]:7.2f} {capped[r].abs().mean():8.2f} {100 * (f.abs() > 20).mean():8.1f}%")

    full = capped.dropna()        # days with every rule (carry) ready
    corr = full.corr()
    print("\nPooled correlation of capped forecasts:")
    print(corr.round(2).to_string())

    weights = probe.weights
    fdm = fdm_from_correlation(weights, corr.to_dict())
    per_etf = {}
    for t, df in panel.items():
        c = df.mul(used).clip(-20, 20).dropna().corr().to_dict()
        per_etf[t] = fdm_from_correlation(weights, c)
    print(f"\nFDM (pooled, 30/30/40, negatives floored at 0): {fdm:.3f}")
    print("FDM per ETF (for information; Stage 5 uses one FDM): "
          + ", ".join(f"{t} {v:.2f}" for t, v in per_etf.items()))

    combined = (full.mul(pd.Series(weights)).sum(axis=1)) * probe.fdm
    print(f"\nWith FDM {probe.fdm} (forecast.py): combined mean |f| {combined.clip(-20, 20).abs().mean():.2f}, "
          f"capped {100 * (combined.abs() > 20).mean():.1f}% of days")


if __name__ == "__main__":
    sys.exit(main())
