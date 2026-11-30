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
carry      (12m distribution yield - (rf + funding_spread)) / annual risk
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
| carry | 61.8 (34 to 134) | **60** | 30 (futures) |

`ma_type=ewma` uses Carver's published EWMAC scalars (our estimate for EWMAs is about 20% higher).

**Carry scalar.** Carver's 30 was set for futures, where carry relative to risk is about twice what
these ETFs show once funding is T-bill + 1%. With 30 the average |carry forecast| is 4.8, so carry would
get roughly half of its 40% weight. Stage 5 uses the ETF estimate, 60, which gives 8.5 after the cap.
`carry_scalar=30` runs the book value.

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
3. Add six files at the project root with the same names and the contents of:
   `carver_lib/starter_core.py`, `carver_lib/rules.py`, `carver_lib/combine.py`,
   `carver_lib/rates.py`, `carver_lib/buffer.py`, `carver_lib/forecast.py`.
4. `DTB3.csv` must be in the Object Store (same file as Stages 3 and 4): Stage 5 defaults to
   `rf_source=dtb3`.
5. Backtest with no parameters for the default run.

## Parameters

Same names as Stage 4. Defaults that differ from Stage 4 are in bold.

| Name | Default | Meaning |
|---|---|---|
| `buffer` | **0.20** | Buffer half-width, fraction of the average position (Stage 4: 0.10) |
| `rf_source` | **dtb3** | Stage 4: lean |
| `funding_spread` | **0.01** | Carry funding = rf + spread (Stage 4: 0) |
| `fdm` | 1.5 | Forecast diversification multiplier, one for all ETFs |
| `carry_scalar` | 60 | 30 = Carver's futures value |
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
