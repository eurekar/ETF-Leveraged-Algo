# Stage 6: wider universe

Stage 5 on 16 ETFs instead of 10. The aim is to cut the correlated-trend concentration behind Stage 5's
drawdown: 87% of it came from Oct 2022 to Mar 2023, when the system was short almost everything into a
broad rally. Rules, weights (30/30/40), scalars, buffer, min_trade, carry model and interest are Stage 5's.

This replaces the earlier Stage 6 plan, a portfolio risk overlay (PR #10, closed unmerged), whose gain was
small (offline replica: Sharpe ex T-bill 0.57 to 0.58, max drawdown -22.4% to -20.9%).

## What changes from Stage 5

| | Stage 5 | Stage 6 |
|---|---|---|
| Universe | SPY EFA EEM VNQ IEF TLT GLD DBC FXE FXY | + HYG EMB SLV USO UNG DBA |
| IDM | 2.0 | 2.1 |
| Carry on futures-based funds | measured from distributions (DBC) | none: DBC, USO, UNG, DBA run on the trend rules only |
| FDM | 1.5 | 1.5, and 1.2 for the trend-only ETFs |

Parameters: `symbols` (default the 16), `idm` (2.1), `no_carry` (default `DBC,USO,UNG,DBA`; `none` keeps
carry everywhere), `fdm_trend` (1.2). All Stage 5 parameters still work.

**Regression check:** `symbols=SPY,EFA,EEM,VNQ,IEF,TLT,GLD,DBC,FXE,FXY`, `idm=2`, `no_carry=none` must
reproduce the Stage 5 default run (5,466 orders).

## How the six were chosen

Fixed criteria, set before any backtest (`research/universe_screen.py`, EOD data):

1. History from 2007 or earlier, so the rules are warm by 2009 at the latest.
2. Median daily dollar volume over the last year of at least $5m.
3. Weekly return correlation with every Stage 5 ETF below 0.85 in absolute value.
4. A source of return the ten lack: inflation-linked rates, credit, individual commodities, currencies.

| ETF | What it adds | Start | $ vol/day | Vol | Highest corr with Stage 5 | Result |
|---|---|---|---|---|---|---|
| TIP | inflation-linked Treasuries | 2006 | $260m | 6% | IEF +0.72 | out: mostly duration (see below) |
| LQD | investment-grade credit | 2006 | $2,960m | 9% | IEF +0.57 | out: duration plus a little credit (see below) |
| HYG | high-yield credit | Apr 2007 | $2,790m | 11% | SPY +0.75 | in |
| EMB | emerging-market dollar debt | Dec 2007 | $550m | 11% | EFA +0.61 | in (ready Mar 2009) |
| SLV | silver | 2006 | $650m | 32% | GLD +0.79 | in |
| USO | crude oil futures | 2006 | $300m | 38% | DBC +0.82 | in |
| UNG | natural gas futures | Apr 2007 | $125m | 49% | DBC +0.30 | in |
| DBA | agriculture futures | 2007 | $6.5m | 17% | DBC +0.59 | in |
| UUP | US dollar index | 2007 | $28m | 8% | FXE -0.95 | out: a mirror of FXE |
| DBE | energy futures | 2007 | $0.2m | 28% | DBC +0.93 | out: liquidity, a copy of DBC |
| FXF | Swiss franc | 2006 | $4.9m | 11% | FXE +0.70 | out: liquidity (borderline) |
| FXA, FXB, FXC | AUD, GBP, CAD | 2006 | $0.7m to $1.9m | 9 to 13% | EFA +0.74 / FXE +0.62 / EFA +0.65 | out: liquidity |
| DBB | industrial metals | 2007 | $1.0m | 23% | DBC +0.62 | out: liquidity |
| BWX | international Treasuries | Oct 2007 | $8m | 9% | FXE +0.76 | out: mostly FX, overlaps FXE |

### Too many debt ETFs: TIP and LQD dropped

The first version added TIP and LQD as well, which made 6 of 18 ETFs debt. Weekly return correlations
2009 to 2025 (negatives floored at 0) show they add almost no independent bets:

| | IEF | TLT | TIP | LQD | HYG | EMB |
|---|---|---|---|---|---|---|
| IEF | 1 | 0.91 | 0.76 | 0.59 | -0.04 | 0.27 |
| TIP | 0.76 | 0.69 | 1 | 0.59 | 0.18 | 0.45 |
| LQD | 0.59 | 0.58 | 0.59 | 1 | 0.62 | 0.69 |
| HYG | -0.04 | -0.07 | 0.18 | 0.62 | 1 | 0.72 |

* Effective number of independent bets (1 / w'Cw, equal weights): all six debt ETFs 1.75; IEF, TLT, HYG,
  EMB alone 1.93. Fewer funds, slightly more bets. The whole universe: 18 ETFs 3.16, the 16 without TIP
  and LQD 3.15.
* TIP is mostly duration: 58% of its weekly variance is explained by IEF. LQD sits between IEF and HYG.
  HYG and EMB are nearly independent of IEF (R² 0.00 and 0.07): they are credit, not duration.
* Low-vol debt eats the 2x leverage cap: in the 18-ETF replica, debt was 61% of gross exposure (31% in
  Stage 5); with 16 it is 50%.

So the trim is structural: keep one duration pair (IEF, TLT, as in Stage 5) and the two credit funds.

Currencies are the biggest gap left: the single-currency ETFs other than FXE and FXY trade too thinly.

## Carry for the new ETFs

Carry is still the trailing 12-month distribution yield against IB funding (`carry_model=asym`).

* **Bond funds (HYG, EMB):** coupons are paid monthly, so the yield is measured well. HYG and
  EMB yield more than funding in most years, so carry is mostly long; this is the main new carry source.
* **SLV:** holds bullion and pays nothing, the same as GLD. A yield of zero is correct: holding silver
  earns nothing, and a short earns interest on its proceeds.
* **Futures-based funds (DBC, USO, UNG, DBA):** their return is futures roll yield plus interest on the
  T-bills held as collateral. Neither is measured by distributions: USO and UNG never distribute (the
  interest stays in the price), and DBC and DBA pay out the T-bill interest only in some years. Measured
  by distributions, carry reads as a short signal whenever T-bills are above 0.75% (yield 0 against the
  interest on short proceeds), which is not real carry. With `asym` funding and the collateral counted as
  income, carry for these funds would sit in its dead zone, so it would always be 0 until the roll yield
  is measured. Stage 6 runs them on the trend rules only, with the weights renormalised and the
  trend-only FDM. This also closes the known DBC gap. Measuring the roll yield from QC futures chains is
  a possible later step.

## Fixed estimates (no strategy returns used)

* **Trend-only FDM 1.2:** 1 / sqrt(w' rho w) over the eight trend rules on the pooled correlation of
  capped forecasts (`research/forecast_scalars.py` method): 1.23 on the 10 ETFs, 1.22 with the new ETFs.
* **IDM 2.1:** the IDM from weekly return correlations (negatives floored at 0) rises 5% from 10 to 16
  ETFs (1.69 to 1.78). Stage 5's 2.0 scaled by that ratio gives 2.1 (18 ETFs: 6%, also 2.1).
* The existing scalars fit the new ETFs: mean |forecast| per trend rule is 8 to 13 on all the candidates.

## Offline replica (`research/portfolio_sim.py`, EOD data, 2008 to 2025)

Approximate; check against QC. The replica reproduces Stage 5 at Sharpe ex T-bill 0.57, drawdown -22.3%
(QC: 0.53, -23.1%).

| Run | Sharpe ex T-bill | before 2016 | 2016 on | Vol | Max DD | Oct 22 to Mar 23 | Days at 2x cap | Orders |
|---|---|---|---|---|---|---|---|---|
| A. Stage 5 | 0.57 | 0.76 | 0.40 | 11.4% | -22.3% | -19.6% | 48% | 5,469 |
| B. Stage 5, DBC trend only | 0.57 | 0.80 | 0.37 | 11.5% | -26.1% | -21.2% | 49% | 5,788 |
| C. 18 ETFs (with TIP, LQD), IDM 2.0 | 0.67 | 1.21 | 0.21 | 9.0% | -22.3% | -16.4% | 68% | 6,451 |
| D. 18 ETFs (with TIP, LQD), IDM 2.1 | 0.66 | 1.23 | 0.19 | 9.1% | -24.1% | -16.9% | 71% | 6,589 |
| E. 18 ETFs, carry on every ETF | 0.71 | 1.20 | 0.31 | 9.0% | -20.1% | -15.8% | 70% | 6,236 |
| **F. Stage 6 default (16, IDM 2.1)** | **0.65** | **1.12** | **0.26** | **9.9%** | **-24.7%** | **-17.4%** | **63%** | **6,624** |
| G. 16 ETFs, IDM 2.0 | 0.67 | 1.15 | 0.26 | 9.7% | -23.8% | -16.6% | 60% | 6,547 |

Runs D and E were made before the debt trim; the trim was chosen from correlations, not from F's result.

What it shows:

* **The Oct 2022 to Mar 2023 loss shrinks only a little** (-19.6% to -17.4%). Nearly every new ETF lost in
  that window too: credit, TIP and silver rallied with everything else. Only UNG made money.
* **Max drawdown does not improve** (-22.3% to -24.7%). The slow bleed from Apr 2023 continues for longer
  (trough Jun 2025 vs Apr 2025).
* **The full-period Sharpe gain is all before 2016**, mostly credit (HYG and EMB together +50 points of
  equity over the whole run, 27 of them before 2016) when carry on high-yield bonds was strongly
  positive. From 2016 on, Sharpe falls from 0.40 to 0.26.
* **The 2x leverage cap now binds on 63% of days** (48% before; 71% with TIP and LQD), so realised vol
  drops to 9.9% against the 12% target. Part of the "diversification" is simply a lower risk level.
  Drawdown relative to vol is worse (2.5x vs 2.0x).
* Run E (carry measured from distributions on the futures funds too) looks better, but it scores the
  short-carry signal that the measurement problem creates. Choosing it on that result would be fitting.

## QC runs

QC project files: `main.py` from this folder plus `starter_core, rules, combine, rates, buffer, forecast,
interest` from `carver_lib`, and `DTB3.csv` in the Object Store (same as Stage 5).

1. Default (no parameters set).
2. Regression check: `symbols=SPY,EFA,EEM,VNQ,IEF,TLT,GLD,DBC,FXE,FXY`, `idm=2`, `no_carry=none` (must
   equal Stage 5).
3. Optional, for attribution: `no_carry=none` (carry on every ETF, as run E).

Compare with `research/compare_stages.py --rf DTB3.csv` and read **Sharpe ex T-bill**.
