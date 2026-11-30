"""
Offline replica of the Stage 5 QuantConnect algorithm (and Stage 6 with the risk overlay),
for diagnosis only. It drives the same carver_lib classes as the QC algorithm, on daily data
from CSV files, so it can look inside a run (positions, exposures, risk) in ways a QC result
file does not show.

It is an approximation of the QC run, not a replacement:
  - prices are EOD Historical Data adjusted closes (QC uses its own adjusted prices)
  - distributions for carry come from the change in Adjusted_close / Close on each ex-date
  - orders fill at the next day's adjusted open (QC: market_on_open)
  - fees: IB fixed, $0.005 a share, $1 minimum, 1% maximum
  - interest: carver_lib/interest.py on the simulated cash and short value, as interest=ibkr
Use it to explain a QC result, and check the headline numbers against QC first.

Input folder: <TICKER>.csv (Date, Open, Close, Adjusted_close) and DTB3.csv (FRED format).

Usage:
  python research/portfolio_sim.py --data path/to/folder [--overlay off|on] [--out sim.pkl]
"""
import argparse
import math
import os
import sys
from datetime import date, timedelta

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "carver_lib"))
from forecast import ForecastSystem, DEFAULT_FDM, DEFAULT_MIN_TRADE      # noqa: E402
from rules import Funding, DEFAULT_RULES                                   # noqa: E402
from rates import StepRate, parse_fred_csv                                 # noqa: E402
from interest import IbkrInterest                                          # noqa: E402
from overlay import RiskOverlay                                            # noqa: E402

UNIVERSE = ["SPY", "EFA", "EEM", "VNQ", "IEF", "TLT", "GLD", "DBC", "FXE", "FXY"]


def load_panel(folder, tickers):
    frames = {}
    for t in tickers:
        df = pd.read_csv(os.path.join(folder, f"{t}.csv"), parse_dates=["Date"]).sort_values("Date")
        df = df[(df.Close > 0) & (df.Adjusted_close > 0)].set_index("Date")
        factor = df.Adjusted_close / df.Close
        ratio = factor.shift(1) / factor
        dy = (1 - ratio).where((ratio < 0.999) & (ratio > 0.7), 0.0).fillna(0.0)
        frames[t] = pd.DataFrame({"close": df.Adjusted_close, "open": df.Open * factor, "dy": dy})
    return frames


def ib_fee(shares, price):
    s = abs(shares)
    if s == 0:
        return 0.0
    fee = max(1.0, 0.005 * s)
    return min(fee, 0.01 * s * price)


def run(folder, tickers=UNIVERSE, start=date(2008, 1, 1), end=date(2025, 12, 31),
        warmup_days=550, cash0=100_000.0, target_risk=0.12, idm=2.0, max_leverage=2.0,
        buffer=0.20, min_trade=DEFAULT_MIN_TRADE, overlay=False, overlay_kw=None, record=True):
    """overlay: True runs Stage 6 (carver_lib/overlay.py RiskOverlay, overlay_kw passed on).
    Returns dict of DataFrames."""
    panel = load_panel(folder, tickers)
    with open(os.path.join(folder, "DTB3.csv")) as f:
        rf_series = StepRate(parse_fred_csv(f.read()), lag_days=1, name="DTB3")
    funding = Funding()
    interest = IbkrInterest()
    systems = {t: ForecastSystem(rules_spec=DEFAULT_RULES, funding=funding, carry_model="asym",
                                 buffer_fraction=buffer, fdm=DEFAULT_FDM, forecast_mode="scaled",
                                 min_trade=min_trade) for t in tickers}
    first = start - timedelta(days=warmup_days)
    dates = sorted(set().union(*[set(df.index) for df in panel.values()]))
    dates = [d for d in dates if first <= d.date() <= end]

    cash, pos = cash0, {t: 0 for t in tickers}
    pending = {}
    last_px = {t: None for t in tickers}
    fees_total, last_interest_day = 0.0, None
    rows, prow, crow = [], [], []
    counts = {"open": 0, "flip": 0, "adjust": 0}
    w = 1.0 / len(tickers)
    ov_obj = RiskOverlay(tickers, target_risk=target_risk, **(overlay_kw or {})) if overlay else None
    for d in dates:
        today = d.date()
        live = today >= start
        # fills at today's open for yesterday's orders
        for t, q in pending.items():
            df = panel[t]
            if d in df.index:
                px = float(df.at[d, "open"])
                cash -= q * px
                fee = ib_fee(q, px)
                cash -= fee
                fees_total += fee
                pos[t] += q
        pending = {t: q for t, q in pending.items() if d not in panel[t].index}
        rf = rf_series.rate_at(today)
        if rf is None:
            rf = rf_series.values[0]
        # interest on the balances carried overnight
        if live:
            if last_interest_day is not None:
                short_value = sum(-pos[t] * last_px[t] for t in tickers if pos[t] < 0 and last_px[t])
                nav = cash + sum(pos[t] * last_px[t] for t in tickers if last_px[t])
                cash += interest.accrue(cash, short_value, nav, rf, (today - last_interest_day).days)
            last_interest_day = today
        for t in tickers:
            df = panel[t]
            if d in df.index:
                last_px[t] = float(df.at[d, "close"])
        equity = cash + sum(pos[t] * last_px[t] for t in tickers if last_px[t])

        plan = {}
        for t, sys_ in systems.items():
            df = panel[t]
            if d not in df.index:
                continue
            dy = float(df.at[d, "dy"])
            if dy > 0:
                sys_.add_distribution(today, dy, 1.0)
            close = float(df.at[d, "close"])
            sys_.add_close(close, today, rf)
            if ov_obj is not None:
                ov_obj.update(t, close, sys_.instrument_risk())
            if not live or not sys_.ready:
                continue
            fc, target, avg = sys_.target(equity, target_risk, close, w, idm)
            plan[t] = (sys_, close, fc, target, avg)
        if ov_obj is not None:
            ov_obj.end_of_day({t for t in tickers if d in panel[t].index})
        if not live or not plan:
            continue
        held = {t: pos[t] * last_px[t] for t in tickers if last_px[t]}
        gross = sum(abs(tg) * px for _, px, _, tg, _ in plan.values())
        gross += sum(abs(held[t]) for t in tickers if t not in plan and t in held)
        scale = 1.0
        if gross > max_leverage * equity > 0:
            scale = max_leverage * equity / gross
        ov, meas = 1.0, {}
        if ov_obj is not None and equity > 0:
            wts = {t: tg * scale * c / equity for t, (_, c, _, tg, _) in plan.items()}
            rks = {t: s_.instrument_risk() for t, (s_, *_r) in plan.items()}
            ov = ov_obj.multiplier(wts, rks)
            meas = ov_obj.last
        for t, (sys_, close, fc, target, avg) in plan.items():
            target, avg = target * scale * ov, avg * scale * ov
            cur = pos[t] + pending.get(t, 0)
            qty, reason = sys_.order_for(cur, fc, target, avg, close)
            if qty:
                counts[reason] += 1
                pending[t] = pending.get(t, 0) + qty
                prow.append((today, t, qty, qty * close, reason))
        if record:
            r = {"date": today, "equity": equity, "cash": cash, "rf": rf, "lev_scale": scale,
                 "overlay": ov,
                 "ov_risk": meas.get("risk"), "ov_jump": meas.get("jump"), "ov_corr": meas.get("corr"),
                 "ov_binding": meas.get("binding")}
            for t in tickers:
                r[f"pos_{t}"] = held.get(t, 0.0)
                if t in plan:
                    r[f"fc_{t}"] = plan[t][2]
                    r[f"risk_{t}"] = plan[t][0].instrument_risk()
                    for name, f in plan[t][0].forecasts(plan[t][1]).items():
                        crow.append((today, t, name, f))
            rows.append(r)
    out = {"overlay_days": dict(ov_obj.binding_days) if ov_obj else None,
           "daily": pd.DataFrame(rows).set_index("date"),
           "orders": pd.DataFrame(prow, columns=["date", "ticker", "qty", "notional", "reason"]),
           "forecasts": pd.DataFrame(crow, columns=["date", "ticker", "rule", "f"]),
           "fees": fees_total, "counts": counts, "interest": dict(interest.totals)}
    return out


def scorecard(daily, rf=None):
    eq = daily.equity
    eq.index = pd.to_datetime(eq.index)
    r = eq.pct_change().dropna()
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    out = {"Annual return %": 100 * ((eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1),
           "Ann. vol %": 100 * r.std() * 16,
           "Sharpe": r.mean() / r.std() * 16}
    rfd = pd.Series(daily.rf.values, index=pd.to_datetime(daily.index)).reindex(r.index) / 252
    ex = r - rfd
    out["Sharpe ex T-bill"] = ex.mean() / ex.std() * 16
    dd = eq / eq.cummax() - 1
    out["Max DD %"] = 100 * dd.min()
    out["DD trough"] = dd.idxmin().date()
    out["DD peak"] = eq[:dd.idxmin()].idxmax().date()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--overlay", default="off", choices=["off", "on"])
    a = ap.parse_args()
    res = run(a.data, overlay=a.overlay == "on")
    for k, v in scorecard(res["daily"]).items():
        print(f"{k:20s} {v}")
    print("overlay binding days", res["overlay_days"])
    print("counts", res["counts"], "fees", round(res["fees"]), "interest", res["interest"])
    if a.out:
        pd.to_pickle(res, a.out)
