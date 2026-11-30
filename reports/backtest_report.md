# 1H/4H Breakout-Retest Backtest Report

## 1. Chronological Split Overview
- **In-Sample (Train, 60%)**: `2026-05-29 07:45 UTC` to `2026-09-17 07:45 UTC` (111.0 days)
- **Out-of-Sample (Unseen Test, 40%)**: `2026-09-17 07:45 UTC` to `2026-11-30 07:45 UTC` (74.0 days)
- **Parameter Discipline**: Locked `breakout_retest` (`lookback=16`, `retest_window=14`, `tol=0.60%`, `min_adx_1h=15.0`, `TP=8.00R`, `atr_sl=0.50`, `max_per_day=2`, `cooldown=2`); zero tuning was performed on the out-of-sample split.

## 2. In-Sample vs. Out-of-Sample Side-by-Side vs. Targets (Combined 6 Coins)

| Metric | Target | In-Sample (60%) | In-Sample Status | Out-of-Sample (40%) | Out-of-Sample Status |
|---|---|---:|---|---:|---|
| Trades / 30 Days (6-coin total) | 20–45 | 23.24 | PASS | 17.84 | BELOW |
| Win Rate (%) | >= 42.0% | 54.65% | PASS | 38.64% | BELOW |
| Avg Win Net R (per Winning Trade) | >= 1.70R | +1.936R | PASS | +2.323R | PASS |
| Avg Net R per Trade | >= +0.10R | +0.616R | PASS | +0.326R | PASS |
| Max Drawdown (R) | <= 15.0R | 7.98R | PASS | 16.28R | ABOVE |
| Longest Losing Streak | <= 8 | 6 | PASS | 7 | PASS |
| Avg Gross R per Trade | — | +0.725R | — | +0.436R | — |
| Avg Fee Drag (R) | — | -0.109R | — | -0.110R | — |
| Total Trades | — | 86 | — | 44 | — |
| Cumulative Net R | — | +52.96R | — | +14.33R | — |

## 3. In-Sample Detailed Results (First 60%)

| Segment | Trades | Trades/30d | Win Rate | Avg Gross R | Avg Fee R | Avg Net R | Cum Net R | Max DD (R) | Max Loss Streak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BTC/USDT | 13 | 3.51 | 38.46% | +0.350R | -0.115R | +0.235R | +3.06R | 3.30R | 3 |
| SOL/USDT | 17 | 4.59 | 58.82% | +1.022R | -0.102R | +0.919R | +15.63R | 2.84R | 2 |
| BNB/USDT | 18 | 4.86 | 72.22% | +0.837R | -0.133R | +0.704R | +12.67R | 1.50R | 1 |
| LINK/USDT | 19 | 5.14 | 68.42% | +0.779R | -0.104R | +0.675R | +12.83R | 2.44R | 2 |
| AVAX/USDT | 12 | 3.24 | 33.33% | -0.172R | -0.091R | -0.263R | -3.16R | 3.98R | 3 |
| XRP/USDT | 7 | 1.89 | 28.57% | +1.799R | -0.096R | +1.703R | +11.92R | 2.32R | 3 |
| COMBINED (6 Coins) | 86 | 23.24 | 54.65% | +0.725R | -0.109R | +0.616R | +52.96R | 7.98R | 6 |

## 4. Out-of-Sample Detailed Results (Remaining 40%)

| Segment | Trades | Trades/30d | Win Rate | Avg Gross R | Avg Fee R | Avg Net R | Cum Net R | Max DD (R) | Max Loss Streak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BTC/USDT | 6 | 2.43 | 50.00% | +0.418R | -0.120R | +0.297R | +1.78R | 2.39R | 2 |
| SOL/USDT | 7 | 2.84 | 42.86% | +0.422R | -0.102R | +0.320R | +2.24R | 2.35R | 3 |
| BNB/USDT | 13 | 5.27 | 15.38% | -0.389R | -0.136R | -0.524R | -6.81R | 7.97R | 7 |
| LINK/USDT | 7 | 2.84 | 57.14% | +0.356R | -0.101R | +0.255R | +1.79R | 2.52R | 2 |
| AVAX/USDT | 6 | 2.43 | 50.00% | +1.645R | -0.080R | +1.564R | +9.39R | 3.23R | 3 |
| XRP/USDT | 5 | 2.03 | 40.00% | +1.282R | -0.092R | +1.190R | +5.95R | 2.32R | 3 |
| COMBINED (6 Coins) | 44 | 17.84 | 38.64% | +0.436R | -0.110R | +0.326R | +14.33R | 16.28R | 7 |

## 5. Data & Hygiene Summary

| Symbol | Timeframe | Source | Candles | Start (UTC) | End (UTC) | Missing Bars | Dups Removed |
|---|---|---|---:|---|---|---:|---:|
| BTC/USDT | 1h | cache | 4441 | 2026-05-29T07:00:00+00:00 | 2026-11-30T07:00:00+00:00 | 0 | 0 |
| BTC/USDT | 15m | cache | 17761 | 2026-05-29T07:45:00+00:00 | 2026-11-30T07:45:00+00:00 | 0 | 0 |
| SOL/USDT | 1h | cache | 4441 | 2026-05-29T07:00:00+00:00 | 2026-11-30T07:00:00+00:00 | 0 | 0 |
| SOL/USDT | 15m | cache | 17761 | 2026-05-29T07:45:00+00:00 | 2026-11-30T07:45:00+00:00 | 0 | 0 |
| BNB/USDT | 1h | cache | 4441 | 2026-05-29T07:00:00+00:00 | 2026-11-30T07:00:00+00:00 | 0 | 0 |
| BNB/USDT | 15m | cache | 17761 | 2026-05-29T07:45:00+00:00 | 2026-11-30T07:45:00+00:00 | 0 | 0 |
| LINK/USDT | 1h | cache | 4441 | 2026-05-29T07:00:00+00:00 | 2026-11-30T07:00:00+00:00 | 0 | 0 |
| LINK/USDT | 15m | cache | 17761 | 2026-05-29T07:45:00+00:00 | 2026-11-30T07:45:00+00:00 | 0 | 0 |
| AVAX/USDT | 1h | cache | 4441 | 2026-05-29T07:00:00+00:00 | 2026-11-30T07:00:00+00:00 | 0 | 0 |
| AVAX/USDT | 15m | cache | 17761 | 2026-05-29T07:45:00+00:00 | 2026-11-30T07:45:00+00:00 | 0 | 0 |
| XRP/USDT | 1h | cache | 4441 | 2026-05-29T07:00:00+00:00 | 2026-11-30T07:00:00+00:00 | 0 | 0 |
| XRP/USDT | 15m | cache | 17761 | 2026-05-29T07:45:00+00:00 | 2026-11-30T07:45:00+00:00 | 0 | 0 |

## 6. Assumptions & v2 Changes Note
- **v1 -> v2 Strategy Refinements**:
  1. **Stricter 1H Trend & Momentum Alignment**: Bullish regime now requires `1H close > 50 EMA`, `1H close > 20 EMA`, `20 EMA > 50 EMA`, and `50 EMA` rising (bearish is the exact mirror). Aligned strictly via `1H.close_time <= 15m.close_time`.
  2. **Deeper 15m Pullback & Strong Confirmation**: Replaced light `50 EMA` grazes with requiring BOTH a `50 EMA` touch and entry into the `swing_lookback=20` local swing zone (`tol=0.40%`), plus a strong directional confirmation candle (`body >= 50%` of range, `close > high[t-1]` for Long / `close < low[t-1]` for Short).
  3. **Structural + ATR Stop Loss & Risk Floor**: Stop Loss is placed beyond the local swing extreme with `0.10%` structural buffer plus `0.35 * ATR(14)`, and trades with `|entry - SL| / entry < 0.45%` are skipped to prevent `fee_r` blowups on micro-wicks.
  4. **Frequency & Risk Controls**: Max 1 open trade per coin, max `4` trades per coin per UTC calendar day, and `2`-bar (`15m`) post-loss cooldown.
- **Zero Lookahead Bias**: `1H` candles are aligned to `15m` candles strictly by `1H.close_time <= 15m.close_time` (`merge_asof(..., direction='backward')`). Entry signals are evaluated only after the `15m` candle closes, and SL/TP checks begin on the next `15m` candle (`i + 1`).
- **Split-Boundary Open Trades**: Any trade still open at the end of the `in_sample` window (or `out_of_sample` window) is **force-closed at the final bar's close price of that split** (`exit_reason=SPLIT_BOUNDARY`) so zero future price action leaks across the train/test boundary. Boundary closes observed: `in_sample=0`, `out_of_sample=0` (total `0`).
- **Conservative Intrabar Fill Order**: If a single `15m` candle touches both Stop Loss and Take Profit, **Stop Loss is assumed hit first** (`-1.00 Gross R`).
- **Fee & Slippage Model**: `0.05%` fee + `0.02%` slippage per side (`0.07%` per side, `0.14%` round-trip), converted to R units via `fee_r = (entry_price + exit_price) * (fee_rate + slippage_rate) / |entry_price - sl_price|`.
- **Target Benchmark Note**: `v34` achieved `+0.171R` Avg Net R (`+1.874R` Avg Win Net R) on In-Sample after fees/slippage (`TP=2.10R`), while `>= +1.70R` Avg Net R per trade at `>= 55%` WR was not reached across 25 honest In-Sample iterations.
