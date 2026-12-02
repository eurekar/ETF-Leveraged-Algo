"""
Stage 6 universe screen: history, liquidity, volatility, distribution yield and correlation of
candidate ETFs against the Stage 5 ten. Uses no strategy returns, so it cannot fit the backtest.

Input: <TICKER>.csv per ETF (Date, Open, High, Low, Close, Adjusted_close, Volume; EOD Historical
Data format) in --data.

Usage: python research/universe_screen.py --data path/to/folder [--candidates TIP,LQD,...]
"""
import argparse
import os

import numpy as np
import pandas as pd

CURRENT = ["SPY", "EFA", "EEM", "VNQ", "IEF", "TLT", "GLD", "DBC", "FXE", "FXY"]
CANDIDATES = ["TIP", "LQD", "HYG", "EMB", "BWX", "FXA", "FXB", "FXC", "FXF", "UUP",
              "SLV", "USO", "UNG", "DBA", "DBB", "DBE"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--candidates", default=",".join(CANDIDATES))
    a = ap.parse_args()
    cand = [t.strip().upper() for t in a.candidates.split(",") if t.strip()]
    px, rows = {}, {}
    for t in CURRENT + cand:
        df = pd.read_csv(os.path.join(a.data, f"{t}.csv"), parse_dates=["Date"]).dropna().set_index("Date")
        df = df[df.Close > 0]
        px[t] = df.Adjusted_close
        f = df.Adjusted_close / df.Close
        r = f.shift(1) / f
        dy = (1 - r).where((r < 0.999) & (r > 0.7), 0.0)
        last = df.loc["2024-12-01":"2025-11-30"]
        rows[t] = {"start": df.index[0].date(),
                   "median $vol 12m ($m)": (last.Close * last.Volume).median() / 1e6,
                   "yield 2013": dy.loc["2013"].sum(), "yield 2023": dy.loc["2023"].sum()}
    P = pd.DataFrame(px).loc["2008":"2025"]
    R = np.log(P).diff()
    W = R.resample("W-FRI").sum(min_count=1)
    C = W.corr()
    for t in rows:
        cc = C.loc[t, [c for c in CURRENT if c != t]]
        top = cc.abs().idxmax()
        rows[t].update({"vol": R[t].std() * 16, "max |corr| vs Stage 5": f"{top} {cc[top]:+.2f}"})
    pd.set_option("display.width", 200)
    print(pd.DataFrame(rows).T.to_string(float_format=lambda x: f"{x:.3f}"))


if __name__ == "__main__":
    main()
