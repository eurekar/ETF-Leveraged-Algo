# Stage 6: portfolio risk overlay

Stage 5 with one addition: every day, after the 2x leverage cap, the overlay measures the risk of the
whole target portfolio and, if it is above a limit, scales every target (and its buffer) down by one
factor. Signals, forecasts, sizing, buffer, min_trade, carry and interest are Stage 5's, unchanged.

The overlay never looks at P&L or drawdown. It only asks "how risky is the portfolio we are about to
hold, given how these ETFs move together?", so it cannot lock the system out the way a stop or a
drawdown rule can.

## Why (drawdown diagnosis, 2026-11-30)

Stage 5's max drawdown on the current code (asym carry, IB interest) is -23% in QC. An offline replica
(`research/portfolio_sim.py`, EOD prices and T-bills) reproduces it closely: -22.4%, peak 2022-10-20,
trough 2025-04-11, 5,476 orders (QC 5,466), Sharpe ex T-bill 0.57 (QC 0.53).

| | Oct 2022 to Mar 2023 | Apr 2023 to Apr 2025 | 2008 to the peak |
|---|---|---|---|
| Equity change | **-19.5%** | -2.8% | |
| ETFs short (average of 10) | 9.2 | 7.7 | |
| Net exposure (x equity) | -1.45 | -1.20 | |
| Estimated portfolio risk (mean, max) | 15.4%, 30.5% | 9.2%, 19.4% | 9.7% mean |
| Realised vol | 17.6% | 10.4% | |
| Average pairwise correlation of ETF P&L | **0.38** | 0.16 | 0.15 |
| P&L by rule family (pts) | carry -11.6, breakout -5.9, mac -5.1 | carry -16.6 (price), offset by interest | |

- The first five months are 87% of the drawdown. Nov 2022 alone was -11.8%. At the peak all ten ETFs
  were short with combined forecasts of -12 to -20.
- The cause is one common bet. With T-bills at 4% to 5%, short credit (T-bill - 0.75%) beat the yield of
  nearly every ETF, so carry said short for 8 or more of the 10 ETFs on 31% of days in 2022, every day in
  2023 and 72% of days in 2024, and on no day before 2022. Trend agreed after the 2022 sell-off. The IDM
  of 2.0 assumes the ten positions are roughly independent (P&L correlation about 0.17); in this phase it
  was 0.38, so the portfolio ran at about 1.3 to 1.5 times its 12% target.
- Phase 2 is small in equity terms: carry lost on price but the short proceeds earned interest.

So concentration is the driver, which is what an overlay addresses. But estimated risk averaged 15.4% in
the bad phase, 1.3x target, and Carver tolerates up to 1.5x. The book overlay therefore trims the
drawdown; it does not remove it.

## The overlay (`carver_lib/overlay.py`)

With `w_i` = target notional / equity (signed, after the leverage cap) and `s_i` = the ETF's 25-day
annual risk (the one used for sizing), `v_i = w_i x s_i`:

| Measure | Formula | Limit | Default |
|---|---|---|---|
| Estimated risk | sqrt(v' C v), C = correlation of the last 125 daily returns | 1.5 x target = **18%** | on |
| Correlation risk | sum \|v_i\| (every correlation at +/-1, worst direction) | 3.25 x target = **39%** | on |
| Jump risk | as estimated risk, with each ETF's 99th-percentile risk to date | 3.5 x target = 42% | **off** |

`multiplier = min(1, limit / measure)` over the measures that are on; every target and buffer is multiplied
by it. Carver's fourth limit, leverage, is already the 2x cap.

**Where the limits come from.** Carver's risk overlay (*Advanced Futures Trading Strategies*): maximum
estimated risk 30%, jump risk 70%, correlation risk 65%, with a 20% risk target. Scaled to our 12% target
as multiples (1.5x, 3.5x, 3.25x). These numbers are from the book as I recall it; please check them against
your copy. They are not tuned: no other value was tried for the estimated or correlation limit.

**Why jump risk is off.** On these ETFs the 99th percentile of each ETF's risk comes from 2008, several times
its usual level, most of all for the bond and currency ETFs that are also the largest positions. With
the book's 3.5x the jump limit bound on 57% of days in the offline run, mostly in calm years (2017: targets
cut by 60% on average). It then acts as a lower risk target based on long-run vol, which is a different
change from a correlation-aware overlay. It is not switched off for performance: in the offline run it
had the *higher* Sharpe (table below). `jump_limit_x=3.5` runs it.

**Correlation window.** 125 days (about six months) of daily returns. Daily returns understate the
correlation between US and non-US ETFs a little (different closes); the correlation-risk measure, which
assumes the worst correlation, covers that case.

## Offline results (research/portfolio_sim.py, not QC)

| | Stage 5 | Stage 6 default | Stage 6 + jump 3.5x |
|---|---|---|---|
| Annual return % | 7.33 | 7.36 | 6.44 |
| Ann. vol % | 11.41 | 11.31 | 8.73 |
| Sharpe ex T-bill | 0.57 | 0.58 | 0.62 |
| <2016 / >=2016 | 0.77 / 0.40 | 0.76 / 0.42 | 0.82 / 0.45 |
| Max DD % | -22.4 | **-20.9** | -16.1 |
| Oct 2022 to Mar 2023 % | -19.5 | -17.7 | -15.1 |
| Orders | 5,476 | 5,437 | 3,987 |
| Days the overlay cuts | 0% | 1.5% | 57% |

Read as: the default overlay acts rarely (68 days: 44 in Sep 2022 to Mar 2023, 18 in late 2008, a few in
2009 and 2020; the estimated-risk limit every time, smallest multiplier 0.75) and takes 1.5 points off
the drawdown, with no change in Sharpe beyond noise. With the jump limit the system runs at about three
quarters of its risk most of the time; drawdown relative to vol is 1.85 against Stage 5's 1.97, so most of
that improvement is lower risk, not better diversification.

With every limit set to 0 the replica reproduces Stage 5 to the cent.

## Running on QuantConnect

1. Create a new Python project, e.g. `CarverStage6`.
2. Replace `main.py` with `stage6_overlay/main.py`.
3. Add eight files at the project root with the same names and the contents of:
   `carver_lib/starter_core.py`, `carver_lib/rules.py`, `carver_lib/combine.py`,
   `carver_lib/rates.py`, `carver_lib/buffer.py`, `carver_lib/forecast.py`, `carver_lib/interest.py`,
   `carver_lib/overlay.py` (new).
4. `DTB3.csv` in the Object Store, as for Stage 5.
5. Backtest with no parameters for the default run.

## Parameters

All Stage 5 parameters, same names and defaults, plus:

| Name | Default | Meaning |
|---|---|---|
| `overlay` | on | `off`: no overlay, must reproduce Stage 5 exactly |
| `risk_limit_x` | 1.5 | Estimated-risk limit, multiple of `target_risk` (0 = off) |
| `corr_limit_x` | 3.25 | Correlation-risk limit, multiple of `target_risk` (0 = off) |
| `jump_limit_x` | 0 | Jump-risk limit (0 = off; book value 3.5) |
| `corr_window` | 125 | Days of returns for the correlation matrix |

Charts added: *Risk overlay* (multiplier) and *Portfolio risk (x target)* (estimated, correlation and jump
risk of the targets before the overlay), weekly. Runtime statistics added: *Overlay avg multiplier* and
*Overlay binds (estimated / correlation / jump)*, the share of days each limit set the multiplier.

## Runs, in order

1. **Check:** `overlay=off`. Must match the Stage 5 default run order for order (same equity, 5,466 orders).
2. **Default:** no parameters.
3. **Reference:** `jump_limit_x=3.5` (the full book overlay). For information; not a candidate to switch to
   on the strength of its Sharpe.
4. Compare on Sharpe ex T-bill:

```powershell
python research/compare_stages.py s5="s5.json" s6_off="s6_off.json" s6="s6.json" s6_jump="s6_jump.json" --split 2016-01-01 --rf DTB3.csv
```

## What to look for

- `s6_off` identical to `s5`.
- *Overlay binds (estimated)* around 1% to 2% of days, mostly Sep 2022 to Mar 2023 and late 2008. Much more
  means the QC correlations differ from the replica's.
- Max DD a point or two better than Stage 5, Sharpe within noise. That is the expected result, not a
  failure: the overlay caps risk at 1.5x target, and the 2022 phase ran at 1.3x on average.
