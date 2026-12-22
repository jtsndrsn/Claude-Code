# PORR optimisation on Databento 1-second MNQ data (Feb 2025 - Nov 2026)

Data: Databento GLBX.MDP3 `ohlcv-1s`, MNQ front month by daily volume, 457 trading days.
Trend warm-up: Webull daily bars for 2024 contracts (back-adjusted continuous series).
Simulator: `fastsim.py`, verified trade-for-trade against `porr_bot/engine.py`
(710 trades / +$34,035 and 709 trades / +$39,689 on two different configs).
All figures: 10 MNQ contracts, $0.70/contract/side commission, no slippage unless stated.

## Method
1. Stage 1 - 4,800 combos: level source (PRE60 07:30-08:30, PRE30 08:00-08:30, PRE90 07:00-08:30,
   ON overnight 17:00-08:30, PD previous-day RTH) x SL (100-400) x R:R (1-5) x entry delay (0-40)
   x breakeven mode x skip-broken. Ranked on 2025 (in-sample), checked on 2026 (out-of-sample).
2. Stage 2 - 396 combos: the 12 most robust stage-1 configs x trend overlay (daily EMA20/50,
   weekly EMA10/20, hourly EMA50; "filter" = with-trend only, "boost" = 1.5x TP with trend)
   x trade-window end (11:00 / 12:00 / 13:00).

## Findings
- Only 940 of 4,800 stage-1 configs were profitable in both years: the edge is narrow.
- Level source: PRE90 (07:00-08:30) > PRE60 > ON (unstable: lost 2025, won 2026) > PRE30 > PD.
- Smaller stops (100-150 ticks) with large targets (R:R 3-5) and breakeven "+1R -> lock +0.5R" form
  a stable family that is profitable in both years across the whole neighbourhood.
- Trend FILTER (skip counter-trend trades) hurt every config tested (-$30k to -$40k median).
- Trend BOOST (1.5x TP on with-trend trades) helped; daily EMA50 best (33/36 configs improved).
- Ending the trade window at 11:00 was slightly better than 12:00/13:00.
- Clean out-of-sample check: the #1 stage-1 config chosen on 2025 alone
  (PRE90 SL150 RR5 d10 BE 1R->0.5R skip on) made +$42.1k in 2025 and +$24.8k in 2026.

## Candidates
| | 2025 | 2026 | Total | Max DD | PF | Win % | Trades | Total w/ 1-tick slippage |
|---|---|---|---|---|---|---|---|---|
| A balanced | +$35,873 | +$36,594 | +$72,467 | $8,670 | 1.47 | 53.6 | 657 | +$65,897 |
| B max profit | +$41,146 | +$46,588 | +$87,734 | $18,032 | 1.42 | 56.4 | 644 | +$81,294 |
| Current settings | +$17,615 | +$16,420 | +$34,035 | $16,643 | 1.11 | 56.6 | 710 | +$26,935 |

A: range 07:00-08:30, trade 08:30-11:00, SL 100, TP 500, BE trigger 100 -> stop +50, entry delay 10,
   one trade per level, skip-broken off, with-trend TP 750 on daily EMA50.
B: same but SL 150, TP 600, BE trigger 150 -> stop +75, with-trend TP 900.

Stage 2 used both years to pick among robust configs, so A/B carry some selection bias; forward-test
in paper before trading size.

## Losing-trade analysis (Setups A and B)
Every trade with market context at entry: `trades_setupA_with_context.csv`, `trades_setupB_with_context.csv`
(range size vs ATR, gap, overnight range, approach speed, 07:30 news shock, VIX level/change,
daily MACD/RSI/Stoch/%B/ADX/Williams %R, 5-min RSI/Stoch at entry, VWAP distance, day of week).
News events (Webull macro calendar) for the 34 worst and 35 best Setup-A days: `news_*_days_setupA.csv`.

- Losers are almost all full stops (302 of 305 for A); 35 days had two stops.
- Most features show no stable difference between winners and losers. Big news shocks, gaps,
  fast approaches and high volatility are, if anything, GOOD for this strategy (skipping them lost money).
- News: worst and best days have the same mix of scheduled events (best days had slightly more CPI/PMI);
  scheduled news did not predict losses.
- Consistent signals across both setups and both years:
  * Trades where daily momentum AGREES with the trade (daily MACD histogram / DI / RSI on the trade's side)
    earn much less per trade than trades against daily momentum (A: +$64/+$12 vs +$147/+$217 per trade).
    Skipping them lowers total profit but cuts drawdown; skipping only when MACD and DI BOTH agree keeps
    ~95% of profit with lower drawdown.
  * Skip the day if VIX fell more than ~0.9 points the previous day: A +$72.5k -> +$85.0k (dd $8.7k -> $8.4k),
    B +$87.7k -> +$101.8k (dd $18.0k -> $14.6k). Helped 2026 in both setups, neutral/positive in 2025.
- Pierce-and-reclaim entries (enter after price trades through the line and back) performed about the same
  as Setup A, not better.
- Fear & Greed index could not be included (CNN blocks automated access).

## Breakout mode on VIX-drop days (VIX closed >0.9 pts lower the previous day)
96 such days (56 in 2025, 40 in 2026). Every one broke at least one range line before 11:00;
46 broke only one side. Fading these days lost money (A -$14.5k, B -$16.9k).
800 breakout configs tested (`breakout_test.py`): buy stop at range high / sell stop at range low
("stop") or limit back at the line after a break ("retest"), offset 0-80, SL 60-200, R:R 1-4, BE on/off,
1-2 trades per day. 284 were profitable in both years; entering right AT the line with a stop order,
wider stops (150-200) and bigger targets (R:R 3-4) were best.

| Combined system (fade normal days, breakout on VIX-drop days) | 2025 | 2026 | Total | Max DD | Losing months |
|---|---|---|---|---|---|
| A, skip VIX-drop days | +$39,613 | +$47,312 | +$86,925 | $8,072 | 4/22 |
| A + breakout (stop @ line, SL 200 / TP 800, BE 200->100, max 2) | +$54,870 | +$75,370 | +$130,240 | $7,819 | 1/22 |
| A + breakout picked on 2025 only (stop @ line, SL 150 / TP 450, no BE) | +$58,981 | +$54,485 | +$113,466 | $7,432 | 3/22 |
| B, skip VIX-drop days | +$41,559 | +$63,056 | +$104,615 | $13,031 | 7/22 |
| B + breakout (stop @ line, SL 200 / TP 800, BE 200->100, max 2) | +$56,816 | +$91,114 | +$147,930 | $8,587 | 4/22 |
| B + breakout picked on 2025 only | +$60,927 | +$70,229 | +$131,156 | $11,096 | 3/22 |

## Breakout stop-loss check (v2.1)
TP 800 / BE 200->100 kept, breakout SL varied (96 VIX-drop days; system = fade A on other days):
| Breakout SL | 2025 | 2026 | Breakout total | Win % | System total | Max DD |
|---|---|---|---|---|---|---|
| 200 | +$15,257 | +$28,058 | +$43,315 | 60% | +$130,240 | $7,819 |
| 250 | +$19,475 | +$27,058 | +$46,533 | 65% | +$133,458 | $9,990 |
| 300 (v2.1 default) | +$21,200 | +$30,558 | +$51,758 | 68% | +$138,683 | $9,240 |
Scaling the BE trigger with the stop (1R) was worse in every case; the fixed 200-tick BE trigger is what helps.

## v3.0 search (~80,000 variations)
Simulator `sys2.py` (fade + VIX-drop breakout system, new options, day/entry filters; reproduces v2.2 within $30 of the
bot engine), batch runner `g2.py`, account-growth model `grow.py`. 10 MNQ, $0.74/side commission.

| | Net | Max DD | Win % | PF | 2025 | 2026 | Losing months |
|---|---|---|---|---|---|---|---|
| v2.2 | +$138,161 | $9,268 | 58.0 | 1.79 | +$60,547 | +$77,614 | 2/22 |
| v3.0 balanced | +$206,890 | $3,948 | 72.4 | 2.32 | +$106,803 | +$100,087 | 1/22 |
| v3.0 without the momentum filter | +$193,234 | $5,572 | 70.6 | 2.05 | +$93,366 | +$99,869 | 1/22 |

v3.0: SL 175 (BE still 100 -> +50), with-trend TP 1000, breakout stops 10 ticks beyond the lines with TP 1200,
skip LONG fades when the prior day's MACD histogram > 0 and +DI > -DI (the same rule for shorts: +$175k, worse).
- Stop loss is the main lever: 120-200 all beat 100 (a 100-tick stop stopped trades out before breakeven).
- Rejected (all lowered profit): trailing stops, partial take-profits, time stops, 1-min RSI entry filter,
  time-of-day cutoff, re-entries, one side only, other trend sources, VIX thresholds other than 0.9,
  and day filters on VIX level, gap, overnight range, ATR, daily RSI/ADX, day of week.
- Out-of-sample: settings chosen on 2025 alone earned $79k-90k in 2026 (v2.2: $77.6k) with lower drawdown.
  The momentum filter was found on both years and only helped 2025: the least proven part.
- Growth plan ($5k, 2 MNQ +2 per $1k profit to 20 MNQ, then 2 NQ +1 per $10k to 5 NQ, NQ $2.00/side):
  v3.0 ends at ~$903k (largest drawdown $19.3k), v2.2 at ~$579k ($44.5k).

## 2021-23 data (Nov 2021 - Jul 2023, 452 days) - added Nov 2026
Databento 1-second MNQ for Nov 2021 - Jul 2023; the Aug 2023 - Dec 2024 gap is treated as no trading.
`sys2.py` loads both periods (`PORR_ONLY=old|new` restricts to one). 10 MNQ, $0.74/side.

| | 2021-23 | 2025-26 | All 44 months | Max DD |
|---|---|---|---|---|
| v2.2 | +$5,465 | +$138,161 | +$143,626 | |
| v3.0 balanced (kept) | +$4,771 (2022: -$11.8k) | +$206,890 | +$211,661 | $23,760 |

- v3 in 2021-23: fades lost (2022 bear market), VIX-drop breakouts made money in every year and both directions.
- 40,000-variation search on 2021-23 only: best there was VIX threshold 0.5 (more breakout days), counter-trend-only
  fades, range 7:30-8:30 or 8:30-8:45, SL 300-400 (~+$120k in 2021-23). Those settings earned only $13k-115k in
  2025-26 (some negative) - tuned to 2022. Not adopted.
- v3 VIX threshold sweep (all 44 months): 0.4 +$214.9k DD $15.9k; 0.5 +$213.7k; 0.7 +$224.1k DD $17.6k;
  0.9 (kept) +$211.7k DD $23.8k. Lower thresholds help 2021-23 a lot, cost 2025-26 some, and results jump between
  neighbouring values. Option to revisit if NQ enters a long downtrend: 0.5-0.6.
- Daily EMA50 distance zones (above/below/near, bands 250-1500 ticks, approach side, sticky N-day switching;
  `g3.py` per-day P&L + `reg*.py`): v3 was flat in every zone in 2022-23 and strong in every zone in 2025-26, so
  distance from the EMA does not explain the bad period. Zone-switched settings chosen on one period lost to plain v3
  on the other. Not adopted. Note: TradingView continuous charts without back-adjustment (B-ADJ) shift the
  price-to-EMA distance by ~70-100 pts for weeks after each roll.
- More trades per day (repeat fades allowed, max 2/3/4/6): +$160k-174k vs +$211.7k; breakout max 3-4 changes nothing.
- Decision: keep v3.0 balanced unchanged; don't let 2022 drive the settings.

## Breakout targets and exit time (Nov 2026)
289 v3 breakout trades on 208 VIX-drop days (`bo_reach.py`). Exits: BE +100 46%, SL 28%, 11:00 close 24%, TP 2%.
- Price reached +1200 ticks from entry before 11:00 on 7% of trades (2025-26: 11%, 2021-23: 3%); before the
  300-tick stop level on 5%. Favorable move reached: 200 ticks 70%, 400 45%, 600 30%, 800 20%, 1000 10%.
- After a BE stop, price came back to the line on 100/132 trades but went on to the original TP on only 10 (5 after
  a retest, like 2026-11-12).
- Breakout TP/BE grid (all 44 months): TP 800 +$212.3k DD $21.9k vs TP 1200 +$211.7k DD $23.8k (equivalent);
  TP 1600 +$217.6k; looser/no BE mainly helps 2021-23 and costs 2025-26 $5-9k. Kept TP 1200 / BE 200->100 for now.
- Holding open trades past 11:00 (no new entries; `xe` option in `sys2.py`): to 12:00 +$211.9k (TP 800) /
  +$204.8k (TP 1200); to 13:00 +$205.7k / +$198.6k with DD up $2-9k. Kept the 11:00 flatten. Data ends 13:00.

## Fast stop-outs study (Nov 2026)
`ff_build.py` writes every v3 trade with pre-entry context (`ff_trades.csv`); `ff_an*.py`, `ff_rules.py` analyse it.
Fast fail = stopped out without ever reaching half the BE trigger (fades 50 ticks, breakouts 100).
- 193 of 1,105 trades (17%), -$199k; 149 fades, 44 breakouts; median 266 s to the stop, 25% within 108 s.
  Most of the quickest filled in the first minute after the 08:30 open.
- News on the 16 quickest (Webull calendar): Powell Jackson Hole at 09:00 CT (2025-08-22, stopped in 3 s), hot CPI
  (2022-10-13), tariff crash VIX 45 (2025-04-07), hot PPI (2026-06-11), day after FOMC (2026-03-19); the rest were
  ordinary open fills (ISM/ADP/PCE days or no news).
- Skip-rule tests (change in net, 2021-23 / 2025-26): 3+ FVGs into the line +$14.5k / -$27.2k; fill in first 2 min
  +$19.4k / -$51.2k; 1m bar >150 ticks in last 15 min +$10.8k / -$86.0k; run >260 ticks into the line +$8.4k / -$38.2k;
  07:30 news shock >3x +$17.5k / -$54.2k; open in top 20% of range +$15.8k / -$34.7k; VIX >25 +$9.6k / -$5.7k.
  Only two helped both periods, both small: skip fades when VIX >30 (+$1.8k / +$3.7k, 71 trades) and skip breakouts
  triggering 1-6 min after the open (+$4.2k / +$2.7k, likely noise).
- No warning sign: FOMC days (0 fast fails, profitable), fills at the 09:00 CT releases (net positive), prior-day
  high/low sweeps, open vs prior-day range, daily RSI, trend direction.
- Conclusion: the conditions behind fast losses (open burst, displacement, news shocks) also produce the winners;
  no filter adopted. Candidate if ever needed: skip fades when VIX >30.

## Open-timing context (Nov 2026)
**First 5 minutes after the open (08:30-08:35)** (`open5.py`, all 44 months, v3 trades):
- Range line broken in 08:30-08:35 on 708 of 907 days. Fades filled on that opening break (402 trades, half of all
  fades): avg $53, -$20.2k in 2021-23, +$41.6k in 2025-26. Fades on days with no line break in the first 5 min:
  avg $317 (154 trades). Skipping the opening-break fades would cost 2025-26 more than it saves.
- Breakouts whose open also took out the overnight high/low in the trade direction: avg $533, positive both periods
  (77 trades). Breakouts filled 08:30-08:35 without that: avg -$20, 27% fast fails (85 trades; skip rule
  +$2.6k / -$0.8k). Both lines broken within 5 min: 16 breakouts, -$9.9k (too few).

**New range high/low in the last 5 minutes of the range (08:25-08:30)** (`late5.py`):
- Late high 119 days, late low 160. The same line breaks first after the open 91% / 84% of the time, but the
  08:30-09:00 move continues only 55% / 46%: no heavy-trend signal.
- Fades into the line price just pushed into: 149 trades, win 73%, fast fails 17%, avg $153 (no worse than normal).
  Breakouts with the late move avg $313 (68); against it (reversal through the other line) avg $541 (35, positive
  both periods, small sample).
- Conclusion for both: no filter adopted.

## Overnight 7% price limit (Nov 2026)
On 2026-11-23 NQ futures hit CME's 7% overnight up-limit before the open; the range high was the limit price and
price ran through it at 08:30 (short stopped out). In the backtest data (860 mornings, Nov 2021 - Nov 2026) the
largest overnight move from the prior settlement was -6.0% (2025-04-07); the limit was never reached. v3.3 adds a
"Limit-move guard" (default on): no trades when the range high/low is within 0.5% of the 7% limit. It never
triggers in the backtest, so results are unchanged.
v3.4: on 2026-11-23 the guard did not fire: vs Friday's close (25,288.25) the pinned high (26,878.50) was +6.3%,
because CME's band uses the 15:00 CT settlement (~25,120) while the chart's daily close can be later. The guard now
also skips when the move is 5%+ and the range high/low was held flat (set 10+ min before the open and still touched
in the last 2 min). Backtest check: only 2022-12-13 had a 5%+ range move and it was not pinned (no trade that day),
so results are unchanged.

## Downtrend mode research for v3.5 (Nov 2026) - nothing adopted
Baseline = v3.5 (fade TP 400 / with-trend TP 800; all 44 months +$210,128, max DD $16,290, 1,113 trades).
Normal days unchanged; each variant applies only on downtrend days, defined from the prior 15:00 CT close
(days with < 50 days of EMA history excluded). Scripts: `downtrend.py`, `live_dt.py`.

| Definition | Downtrend days 2021-23 | 2025-26 |
|---|---|---|
| D1: close < EMA50 and EMA50 lower than 5 days ago | 189 of 401 | 128 of 457 |
| D2: 20-day return < -5% | 114 of 401 | 43 of 457 |
| D3: close < EMA20 and close < EMA50 | 172 of 401 | 137 of 457 |

Change vs v3.5 on downtrend days (2021-23 / 2025-26), and all-44-month net / max DD:
| Variant | D1 | D2 | D3 |
|---|---|---|---|
| a skip long fades | +6.0k / -16.0k (200.1k, 13.5k) | +2.4k / -7.4k (205.0k, 15.1k) | +4.3k / -20.7k (193.7k, 14.2k) |
| b1 long fades TP 300 | -0.3k / -0.8k | +1.0k / -2.0k | +0.6k / -3.4k |
| b2 long fades TP 350 | 0 / -0.8k | +0.8k / -1.0k | 0 / -1.5k |
| b3 long fades SL 120 | -0.9k / -3.3k | -2.2k / -2.4k | +0.2k / -3.0k |
| b4 long fades SL 150 | +0.9k / -0.4k | +0.1k / -0.5k | **+1.6k / +0.1k** (211.9k, 16.0k) |
| c breakout mode every downtrend day | -21.6k / -52.8k (136k, 33.6k) | -45.3k / -10.8k | -28.8k / -73.3k |
| d1 short-only breakouts on VIX days | +0.3k / -16.2k | +5.1k / -8.2k | +8.5k / -17.3k |
| d2 short-only breakouts every downtrend day | -4.2k / -69.7k | -18.5k / -24.0k | -3.3k / -85.4k |
| e1 VIX threshold 0.6 in downtrends | +19.6k / -10.0k | **+11.4k / 0** (221.5k, 15.6k) | +15.4k / -10.0k |
| e2 VIX threshold 0.5 in downtrends | +15.7k / -5.6k | +5.7k / -1.4k | +13.0k / -5.6k |
| f skip long fades filled 08:30-08:32 | -2.6k / -8.2k | -3.7k / -5.4k | -1.5k / -10.2k |

Win rates barely move (59-67% on downtrend days); breakout-every-day variants drop to 52-61% and blow up drawdown.
- Only D3 + long-fade SL 150 improves both periods, by +$1.6k / +$0.1k: noise, not an edge.
- D2 + VIX 0.6 is best when picked on either period (+$11.4k 2021-23, unchanged 2025-26 because no D2 day there
  had a VIX drop between 0.6 and 0.9); it ties rather than improves 2025-26, so it fails the "both periods" rule.
- Picked on 2021-23 with D1/D3, the best rule (VIX 0.6) costs $10k in 2025-26.
- Skipping long fades (the intuitive downtrend rule) helps 2021-23 but costs $7-21k in 2025-26.

Live check Nov 9-27 2026 (Webull 1-minute bars, 14 sessions, Thanksgiving excluded): every day was a D1/D3
downtrend day (13 were D2). v3.5 +$6,465; D3 + long SL 150 +$7,090 (five long-fade stops cost $765 instead of $890);
D2 + VIX 0.6 +$6,465 (no change). Long fades stopped out on 5 of 7 tries in this stretch. Nov 23 shows +$235 on
1-minute bars but was a real stop-out at the 7% limit; v3.4's guard now skips that day.
Decision: no change to `strategies/porr.pine`. Candidates to re-check with more downtrend data: D2 + VIX 0.6,
D3 + long-fade SL 150.

## v3.7: breakouts only below the GEX gamma flip (Dec 2026) - untested
Owner decision 2026-12-01: a VIX-drop day trades breakouts only if price at 08:30 is below that day's gamma flip
(GEX inputs in the script); above the flip it trades the normal fades. With no flip entered for the day the VIX rule
is unchanged. Rationale: negative gamma (below the flip) is when dealer hedging extends moves. Not backtested: no
historical GEX yet (Webull history is being collected daily from 2026-12-01; ThetaData/Databento OPRA would allow a
backtest). Re-check once enough VIX-drop days with GEX levels have accumulated.
v3.8 (same day): the decision moved to the bridge (uses its own 07:00 flip; no daily alert re-creation).
2026-12-17: switched OFF by the owner (script input "Gamma-flip rule for breakout days" = Off). It was untested,
the chart/Strategy Tester could not show the bridge's fade swaps, and 2026-12-17 lost ~$91 on a fade where the
script's BO Long won. Keep scoring VIX-drop days both ways against the saved flips; revisit with real data.

## Momentum filter by market trend (Dec 2026)
Long fades from `trades_setupA/B_with_context.csv` (Feb 2025 - Nov 6 2026, older A/B engines, not v3.8), split by
trend from the prior NDX daily close (Uptrend: close > EMA50 and EMA50 rising over 5 days; Downtrend: the reverse).
Script `mom_by_trend.py`. Net (trades, avg per trade):
| Trend | Momentum up (skipped by filter) A / B | Momentum not up (kept) A / B |
|---|---|---|
| Uptrend | -$6,845 (80, -$86) / -$9,152 (78, -$117) | +$28,941 (141, +$205) / +$44,836 (136, +$330) |
| Downtrend | never fires | +$10,509 (84, +$125) / +$8,963 (83, +$108) |
| Mixed | 1 trade | +$480 / -$270 |
- The filter only acts in uptrends. There, longs after the daily trend is already stretched up lost money;
  longs on cooled-off pullbacks inside an uptrend were the best long trades.
- By year the skipped trades lost in 2025 (A -$7.9k, B -$14.0k) but made money in 2026 (A +$1.0k, B +$4.8k).

## Fades by price vs session VWAP at entry (Dec 2026)
VWAP from 1-minute bars 08:30 CT to entry (`vwap_dist_t` in the A/B trade files; none for 08:30 fills).
Script `vwap_split.py`. Net (trades, avg, win %):
| | Setup A | Setup B |
|---|---|---|
| Long, price BELOW VWAP | +$35,228 (248, +$142, 56%) | +$52,416 (236, +$222, 58%) |
| Long, price ABOVE VWAP | -$5,415 (30, -$180, 27%) | -$9,186 (34, -$270, 41%) |
| Short, price ABOVE VWAP | +$37,766 (246, +$154, 56%) | +$35,203 (238, +$148, 59%) |
| Short, price BELOW VWAP | -$9,462 (33, -$287, 21%) | -$174 (36, -$5, 44%) |
| 08:30 fills (no VWAP yet) | Long +$2,758 / Short +$11,592 | Long +$383 / Short +$9,092 |
- Fades on the wrong side of VWAP lost in both years (except B shorts, 2026 +$4.6k). Samples are small (30-36).
- Only 9-11 of the losing longs were already skipped by the momentum filter; the rest still lost $1.5k / $4.2k.
- Candidate rule (untested on v3.8): skip a long fade if price is above VWAP, a short fade if below.
- "Opens above/below VWAP" at 08:30 needs an overnight (Globex) VWAP, not in this data.

### VWAP rule on v3.8 (TradingView Deep Backtesting, MNQ1! 1m, 2025-01-01 to 2026-12-18)
Backtest-only copy of v3.8 (visuals/alerts removed, VIX from TVC:VIX) saved in TradingView as
"PORR v3.8 VWAP test (backtest only)"; with the filter off it matches the live script exactly. The rule skips
(cancels) a long fade while the bar closes above VWAP and a short fade while it closes below.
| VWAP rule | Net | Max DD | Trades | Win % | PF |
|---|---|---|---|---|---|
| Off (v3.8) | +$183,092 | $9,713 | 635 | 67.7 | 1.95 |
| Session VWAP from 08:30 CT | +$167,334 | $9,713 | 620 | 65.5 | 1.84 |
| Globex VWAP from 17:00 CT | +$142,168 | $11,434 | 542 | 65.5 | 1.79 |
Both lose money vs v3.8: the older-engine VWAP split did not carry over. Not adopted.
