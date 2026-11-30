# Stage 5: non-binary forecasts

Stage 4 with the position sized by forecast strength instead of a binary vote (*Leveraged Trading*:
forecast scaling, capping and the forecast diversification multiplier). Rules, 30/30/40 family
weights, universe, risk target, IDM, 2x leverage cap, daily re-sizing and buffer are Stage 4's.

## What changes from Stage 4

| | Stage 4 | Stage 5 |
|---|---|---|
| Each rule gives | a vote, +1 / -1 | a forecast, raw x scalar, capped at +/-20 (average \|f\| about 10) |
| Combined | sign of the weighted vote | FDM x weighted average forecast, capped at +/-20 |
| Target | direction x average position | combined / 10 x average position |
| Sign change | close and reverse straight to target | buffer only: trade to the nearest edge |

Raw forecasts:

```
mac        (fast MA - slow MA) / daily price risk        daily price risk = price x annual risk / 16
breakout   EWMA(span n/4) of (close - mid of n-day range) / range
carry      (12m distribution yield - funding) / annual risk     funding: "Funding and interest" below
```

Annual risk is the same 25-day estimate used for sizing.

## Scalars and FDM (fixed, `carver_lib/forecast.py`)

Estimated once with `research/forecast_scalars.py` on pooled daily data for the ten ETFs, 2007 to 2025
(EOD prices, adjusted closes, distributions from the adjustment factor, funding = T-bill + 1%).
A scalar is 10 / pooled mean |raw forecast|. It sets scale only and uses no returns, so it does not fit
the backtest.

| Rule | Estimate (range across ETFs) | Used | Carver's value |
|---|---|---|---|
| mac 8/32 SMA | 5.10 (4.7 to 5.5) | 5.1 | none for SMAs (EWMA: 5.3) |
| mac 16/64 SMA | 3.56 (3.1 to 3.9) | 3.6 | (EWMA: 3.75) |
| mac 32/128 SMA | 2.42 (2.1 to 2.7) | 2.4 | (EWMA: 2.65) |
| mac 64/256 SMA | 1.62 (1.3 to 1.9) | 1.6 | (EWMA: 1.87) |
| breakout 40 / 80 / 160 / 320 | 36.6 / 36.8 / 37.1 / 38.1 | 37 | different formula (x40 then ~0.7) |
| carry, `carry_model=sym` | 61.8 (34 to 134) | **60** | 30 (futures) |
| carry, `carry_model=asym` | 142.1 (96 to 401) | **140** | |

`ma_type=ewma` uses Carver's published EWMAC scalars (our estimate for EWMAs is about 20% higher).

**Carry scalar.** Carver's 30 was set for futures, where carry relative to risk is about twice what
these ETFs show once funding is T-bill + 1%. With 30 the average |carry forecast| is 4.8, so carry would
get roughly half of its 40% weight. Stage 5 uses the ETF estimate, 60, which gives 8.5 after the cap.
`carry_scalar=30` runs the book value.

**Asymmetric carry scalar.** Re-estimated the same way for `carry_model=asym` (same data and T-bill table,
IB terms): 142, rounded to **140**. Carry is 0 on 41% of ETF-days (the dead zone), so the non-zero
forecasts are larger: mean |f| 11.8 when non-zero, 18% of days at the cap, 6.9 over all days after the cap.
Shares of days long / zero / short by ETF: SPY 48/29/23, EFA 62/19/20, VNQ 77/16/7, IEF 45/42/14,
GLD 0/56/44, DBC 3/73/25, FXY 0/60/40. FDM with 140 re-checked: 1.50, unchanged; combined mean |f| 8.8.
Scale only; not fitted to returns.

With these scalars the share of days a single forecast hits the cap is about 10% for the crossovers and
carry, 0% for breakouts (their raw value is bounded).

**FDM.** 1 / sqrt(w' rho w), with the 30/30/40 weights (7.5% per trend rule, 40% carry) and the pooled
correlation of capped forecasts, negative correlations set to 0: 1.48, rounded to **1.5**, one value for
all ETFs (per-ETF estimates 1.35 to 1.59, for information only). Neighbouring trend speeds correlate 0.7
to 0.9; carry correlates about 0.1 with every trend rule, which is where most of the diversification
comes from. With FDM 1.5 the combined forecast averages 8.6 in absolute value and hits the +/-20 cap on
about 5% of days.

In an ETF's first year carry is not ready; the trend rules' weights are renormalised and the same FDM is
used, so positions are slightly smaller then.

## Funding and interest (`carry_model`, `interest`)

Shared by Stages 3, 4 and 5 (`carver_lib/rules.py`, `carver_lib/interest.py`). Added 2026-11-30 after the
Stage 5 drawdown diagnosis: with one symmetric funding rate (T-bill + 1%), carry pointed short for all ten
ETFs from 2023 to 2025, as if a short earned T-bill + 1% on its proceeds. And LEAN booked no interest at
all, so carry's funding was a signal input with no matching cash flow.

**What QC books.** Nothing. `InteractiveBrokersBrokerageModel` inherits
`DefaultBrokerageModel.GetMarginInterestRateModel`, which returns `MarginInterestRateModel.Null` (only some
crypto-futures models override it; LEAN `master`, checked 2026-11-30). Cash earns no interest and there is
no stock borrow fee. So before this change a margin loan was free and short proceeds earned nothing.

**IBKR Pro terms used** (IB's pages, read 2026-11-30):

| | IB schedule | Default |
|---|---|---|
| Margin loan, USD | BM + 1.5% to $100k, + 1% to $1m, + 0.75% to $50m, + 0.5% above; blended across tiers; a benchmark below 0 counts as 0 | `long_spread=0.015` (tier I; other tiers fixed in `interest.py`) |
| Credit interest on cash | BM - 0.5% on balances above $10k; full rate from NAV $100k, proportionally less below; no negative USD rate | `cash_spread=0.005` |
| Short sale proceeds | held in the cash balance; IB lists proceeds interest and a daily borrow fee | treated as cash (net balance) |
| Borrow fee | no fixed published number; "general collateral" for liquid names | `borrow_fee=0.0025` (assumption) |

Accrual is daily, actual days / 360. Sources: [margin rates](https://investors.interactivebrokers.com/en/trading/margin-rates.php),
[interest rates](https://www.interactivebrokers.com/en/accounts/fees/pricing-interest-rates.php),
[short sale cost](https://www.interactivebrokers.com/en/pricing/short-sale-cost.php),
[short proceeds examples](https://www.interactivebrokers.co.uk/es/index.php?f=38435&nhf=T) (interest = balance x (BM -/+ spread) / 360, 0 if negative).
IB's benchmark is its own reference rate built from Fed funds and deposit rates; the 3-month T-bill
(`rf_source=dtb3`) stands in for it. The spreads are assumed constant over 2008-2025 (IB does not publish
their history); the zero floor matters more than the exact spread in 2009-15 and 2020-21.

Not modelled: IB's older example schedule paid less (or nothing) on short proceeds under $100k, which an
account this size would hit; the borrow fee is one assumed number for all ten ETFs.

**Signal, `carry_model=asym` (default).**

```
long carry  = yield - (rf + long_spread)                     cost of a dollar of margin loan
short carry = max(0, rf - cash_spread) - borrow_fee - yield  what a dollar shorted earns, net
carry       = long carry if > 0;  -short carry if > 0;  else 0  (no opinion: votes 0, forecast 0)
raw         = carry / annual risk                             (as before)
```

At rf 4% the dead zone is yields between 3.25% and 5.5%; near zero rates it is everything below 1.5%, so
gold (no yield) is short on carry only once the T-bill is above 0.75%. The long side uses the full margin
rate: when the account is borrowing (the 2x cap binds about half the days) that is the cost of the
marginal dollar. When it holds spare cash the true marginal cost is lower (forgone credit, rf - 0.5%); the
P&L books the actual balance either way. `funding_spread` is used only by `carry_model=sym`.

**P&L, `interest=ibkr` (default).** Each day, before trading, the algorithm adds IB's interest for the
calendar days since the last bar to cash: margin interest when cash is negative, credit interest when it is
positive, borrow fee on the short market value. Chart *Interest (cumulative $)*; runtime statistics
*Interest: margin loan / cash credit / borrow fee / net*.

Because equity now earns interest on idle cash, the scorecard's plain Sharpe is no longer close to an
excess return. Use `compare_stages.py --rf DTB3.csv` and read *Sharpe ex T-bill* for these runs; for
`interest=none` runs the plain *Sharpe* is the comparable number.

**Reproducing earlier runs:** `carry_model=sym interest=none` plus that run's own `rf_source` and
`funding_spread` (Stage 5's carry scalar is then 60 automatically).

## Minimum trade size (cost-based)

The first default run (buffer 0.2, no minimum) made 18,390 buffer adjusts, three times Stage 4, and
fees rose from 0.27% to 0.57% of equity a year. The buffer was applied correctly. The combined forecast
moves about 0.4 points a day against a buffer of +/-2 points, so most resizes are small: about $1,100 at
$100k. IB charges a minimum of $1 per order, so small resizes cost more per dollar than big ones.
Carver's buffer assumes costs proportional to the size of the trade.

Stage 5 therefore skips any buffer adjust worth less than `min_trade` dollars. The value comes from the
fee schedule, set before any run with it and never swept:

```
IB fixed pricing (QC's InteractiveBrokersFeeModel):  $0.005 per share, minimum $1 per order
proportional cost of these ETFs:  commission ~0.5 bp at a $100 share + half-spread ~1-2 bp  ~ 2 bp
require the $1 minimum to cost no more than that:   $1 / X <= 0.0002   ->   X = $5,000
```

- Opens and flips always trade. Only `Adjust` orders are filtered.
- A skipped resize leaves the position outside the buffer until the gap to the edge is worth $5,000,
  then it trades to the edge as usual. While the leverage cap binds, a small trim may wait the same way.
- In dollars, not percent of equity: in a bigger account $5,000 is a smaller share of each position,
  as it should be, since the $1 is a smaller share of each order.
- Mechanical check offline (same 10-ETF simulation that reproduced the QC run's 18,417 adjusts and
  0.53% fees): with $5,000, adjusts fall to about 4,600 and estimated fees to about 0.15% a year,
  average trade 3.8% of equity. Only order counts and fees were looked at, not returns.
- Runtime statistic *Resizes skipped (< min_trade)* counts the skipped adjusts.

## Running on QuantConnect

1. Create a new Python project, e.g. `CarverStage5`.
2. Replace `main.py` with `stage5_forecasts/main.py`.
3. Add seven files at the project root with the same names and the contents of:
   `carver_lib/starter_core.py`, `carver_lib/rules.py`, `carver_lib/combine.py`,
   `carver_lib/rates.py`, `carver_lib/buffer.py`, `carver_lib/forecast.py`, `carver_lib/interest.py`.
4. `DTB3.csv` must be in the Object Store (same file as Stages 3 and 4): Stage 5 defaults to
   `rf_source=dtb3`.
5. Backtest with no parameters for the default run.

## Parameters

Same names as Stage 4. Defaults that differ from Stage 4 are in bold.

| Name | Default | Meaning |
|---|---|---|
| `buffer` | **0.20** | Buffer half-width, fraction of the average position (Stage 4: 0.10) |
| `rf_source` | **dtb3** | Stage 4: lean |
| `funding_spread` | **0.01** | `carry_model=sym` only: carry funding = rf + spread (Stage 4: 0) |
| `fdm` | 1.5 | Forecast diversification multiplier, one for all ETFs |
| `carry_scalar` | 140 (asym) / 60 (sym) | 30 = Carver's futures value |
| `carry_model` | asym | `sym`: earlier symmetric rule, rf + funding_spread both sides |
| `long_spread`, `cash_spread`, `borrow_fee` | 0.015, 0.005, 0.0025 | IB terms (see "Funding and interest") |
| `interest` | ibkr | `none`: no interest booked, as before |
| `forecast_mode` | scaled | `binary`: every forecast +/-10 by the Stage 3 vote, Stage 4 order logic |
| `min_trade` | 5000 | Skip buffer adjusts worth less than this many dollars (0 in binary mode unless set) |

`resize`, `wait_for_flip` and `stop_fraction` are not used.

Runtime statistics added: *Avg |forecast|* (combined, over ETF-days) and *Forecast capped* (share of
ETF-days at +/-20). The *Combined forecast* chart replaces Stage 4's *Combined vote*. Order tags give the
combined forecast and every rule's forecast.

## Runs, in order

1. **Check:** `forecast_mode=binary`. Must match the Stage 4 run with `buffer=0.2`, `rf_source=dtb3`,
   `funding_spread=0.01` order for order (`tests/test_stage5.py` checks the same offline).
2. **Default:** no parameters (min_trade $5,000). The earlier run without it is `min_trade=0`.
3. Optional: `carry_scalar=30` (book value) for reference. Pick nothing on the basis of these results.
4. Compare:

```powershell
python research/compare_stages.py s4="s4_b20_dtb3.json" s5_mt0="s5_mt0.json" s5="s5.json" --split 2016-01-01
```

Stage 4 at those settings: scorecard Sharpe 0.50 (>=2016 0.29), max DD -33%, 623 opens, turnover 13.7x,
fees 0.27%/yr. Stage 3 at T-bill + 1%: 0.44.

## What to look for

- Lower turnover than Stage 4: positions move smoothly with the forecast instead of jumping a full size
  on every vote flip, and weak signals give small positions.
- Avg |forecast| near 8 to 10. Much lower means the system runs below its risk target.
- Realised vol: the FDM restores the risk lost by averaging rules, so vol should be close to Stage 4's.
- Sharpe in both halves; a gain under about 0.1 is within noise.
