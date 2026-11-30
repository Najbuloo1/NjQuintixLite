"""Unit tests for zero-lookahead alignment, conservative fills, R-unit math, and split isolation."""

from __future__ import annotations

import unittest

import pandas as pd

from backtester.config import BacktestConfig
from backtester.data_loader import TF_MS, normalize_ohlcv_df
from backtester.engine import (
    TradeRecord,
    check_intrabar_exit,
    compute_chronological_split_ms,
    compute_fee_r,
    compute_metrics,
    simulate_split,
)
from backtester.strategy import (
    evaluate_breakout_retest_at_bar,
    evaluate_signal_at_bar,
    prepare_breakout_retest_frame,
    prepare_strategy_frame,
)


def _make_ohlcv(start_ms: int, count: int, step_ms: int, closes: list[float] | None = None) -> pd.DataFrame:
    rows = []
    for idx in range(count):
        ts = start_ms + idx * step_ms
        c = closes[idx] if closes is not None else 100.0 + idx * 0.5
        rows.append(
            {
                "open_time_ms": ts,
                "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                "open": c - 0.2,
                "high": c + 0.5,
                "low": c - 0.5,
                "close": c,
                "volume": 1000.0,
            }
        )
    return pd.DataFrame(rows)


class BacktesterTests(unittest.TestCase):
    def test_zero_lookahead_1h_alignment(self) -> None:
        cfg = BacktestConfig(ema_period=3, fast_ema_period=2)
        start_ms = 1_700_000_400_000  # aligned to hour boundary? Let's use exact hour multiple
        start_ms = (start_ms // TF_MS["1h"]) * TF_MS["1h"]

        # 5 hourly bars: first 4 rising (bullish), 5th crashes sharply (bearish)
        h1_closes = [100.0, 102.0, 104.0, 106.0, 50.0]
        df_1h = _make_ohlcv(start_ms, len(h1_closes), TF_MS["1h"], h1_closes)

        # 15m bars spanning the same 5 hours (20 bars)
        df_15m = _make_ohlcv(start_ms, 20, TF_MS["15m"])

        aligned = prepare_strategy_frame(df_1h, df_15m, cfg)

        # Bar index 15 is 15m bar [3h45m, 4h00m], closing at 4h00m -> sees 1H bar 3 (closes at 4h00m, bullish=1)
        self.assertEqual(int(aligned["regime_1h"].iat[15]), 1)

        # Bar index 16..18 are 15m bars inside hour 4 (closing at 4h15m, 4h30m, 4h45m).
        # Hour 4's 1H bar (which crashes to 50.0) does NOT close until 5h00m, so regime MUST still be 1!
        for idx in (16, 17, 18):
            self.assertEqual(int(aligned["regime_1h"].iat[idx]), 1, f"Lookahead detected at 15m idx {idx}")

        # Bar index 19 closes at 5h00m -> now 1H bar 4 is closed, regime flips to -1
        self.assertEqual(int(aligned["regime_1h"].iat[19]), -1)

    def test_conservative_sl_first_intrabar_fill(self) -> None:
        # LONG: both SL (95) and TP (110) touched in [low=94, high=112] -> must hit SL first
        res_long = check_intrabar_exit("LONG", high=112.0, low=94.0, sl_price=95.0, tp_price=110.0, tp_r=1.85)
        self.assertIsNotNone(res_long)
        exit_p, gross_r, reason = res_long
        self.assertEqual(exit_p, 95.0)
        self.assertEqual(gross_r, -1.0)
        self.assertEqual(reason, "SL")

        # SHORT: both SL (105) and TP (90) touched in [low=88, high=106] -> must hit SL first
        res_short = check_intrabar_exit("SHORT", high=106.0, low=88.0, sl_price=105.0, tp_price=90.0, tp_r=1.85)
        self.assertIsNotNone(res_short)
        exit_p, gross_r, reason = res_short
        self.assertEqual(exit_p, 105.0)
        self.assertEqual(gross_r, -1.0)
        self.assertEqual(reason, "SL")

    def test_fee_and_net_r_math(self) -> None:
        # Entry=100, SL=98 (risk=2), Exit=103.70 (TP at 1.85R)
        # Cost per side = 0.05% + 0.02% = 0.07% = 0.0007
        # Total cost quote = (100 + 103.70) * 0.0007 = 0.14259
        # fee_r = 0.14259 / 2.0 = 0.071295
        fee_r = compute_fee_r(
            entry_price=100.0,
            exit_price=103.70,
            risk_quote=2.0,
            fee_rate=0.0005,
            slippage_rate=0.0002,
        )
        self.assertAlmostEqual(fee_r, 0.071295, places=6)
        self.assertAlmostEqual(1.85 - fee_r, 1.778705, places=6)

    def test_split_boundary_closes_open_trade_without_leakage(self) -> None:
        cfg = BacktestConfig(strategy_mode="pullback", ema_period=3, swing_lookback=3, min_risk_pct=0.001, max_risk_pct=0.05, tp_r=1.85)
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        n_bars = 20

        # Build aligned DataFrame directly where bar 15 triggers a LONG signal and bar 16..19 stay flat
        # so the trade is still open at split_idx=18.
        rows = []
        for idx in range(n_bars):
            ts = start_ms + idx * TF_MS["15m"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "ema_50_15m": 100.1,
                    "regime_1h": 1 if idx >= 15 else 0,
                }
            )
        # Bar 15: dips below ema_50_15m (low=98.0 <= 100.1) and closes bullish above ema (open=99.0, close=101.0)
        rows[15]["open"] = 99.0
        rows[15]["low"] = 98.0
        rows[15]["high"] = 101.2
        rows[15]["close"] = 101.0

        df = pd.DataFrame(rows)
        in_trades = simulate_split(df, "BTC/USDT", "in_sample", 0, 18, cfg, starting_trade_id=1)

        self.assertEqual(len(in_trades), 1)
        self.assertEqual(in_trades[0].exit_reason, "SPLIT_BOUNDARY")
        self.assertEqual(in_trades[0].exit_time, df["timestamp"].iat[17].strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_metrics_drawdown_and_streak(self) -> None:
        trades = [
            TradeRecord(1, "in_sample", "BTC/USDT", "LONG", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 100, 98, 103.7, 103.7, 1.85, 0.05, 1.80, "W", "TP"),
            TradeRecord(2, "in_sample", "BTC/USDT", "LONG", "2026-01-02T00:00:00Z", "2026-01-02T01:00:00Z", 100, 98, 103.7, 98.0, -1.00, 0.05, -1.05, "L", "SL"),
            TradeRecord(3, "in_sample", "BTC/USDT", "LONG", "2026-01-03T00:00:00Z", "2026-01-03T01:00:00Z", 100, 98, 103.7, 98.0, -1.00, 0.05, -1.05, "L", "SL"),
            TradeRecord(4, "in_sample", "BTC/USDT", "LONG", "2026-01-04T00:00:00Z", "2026-01-04T01:00:00Z", 100, 98, 103.7, 103.7, 1.85, 0.05, 1.80, "W", "TP"),
        ]
        m = compute_metrics(trades, "BTC/USDT", "in_sample", calendar_days=30.0)
        self.assertEqual(m.total_trades, 4)
        self.assertAlmostEqual(m.win_rate_pct, 50.0)
        self.assertAlmostEqual(m.trades_per_30d, 4.0)
        self.assertAlmostEqual(m.cum_net_r, 1.50)
        self.assertAlmostEqual(m.max_drawdown_r, 2.10)
        self.assertEqual(m.longest_losing_streak, 2)

    def test_chronological_split_and_dedup(self) -> None:
        start_ms = 1_700_000_400_000
        df = _make_ohlcv(start_ms, 10, TF_MS["15m"])
        # Duplicate row 2 and drop row 5 to test hygiene
        dup = pd.concat([df.iloc[:5], df.iloc[[2]], df.iloc[6:]], ignore_index=True)
        norm, missing, dups_removed = normalize_ohlcv_df(dup, "15m")
        self.assertEqual(dups_removed, 1)
        self.assertEqual(missing, 1)
        self.assertTrue(norm["open_time_ms"].is_monotonic_increasing)

        min_ms, split_ms, max_ms = compute_chronological_split_ms({"BTC/USDT": norm}, 0.60)
        self.assertLess(min_ms, split_ms)
        self.assertLess(split_ms, max_ms)

    def test_v2_1h_regime_requires_ema20_and_ema50_alignment(self) -> None:
        cfg = BacktestConfig(ema_period=4, fast_ema_period=2)
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        # Rising then sharp dip: bar 5 drops below ema_20 while still above or near ema_50 -> neutral (0)
        h1_closes = [100.0, 102.0, 104.0, 106.0, 108.0, 103.0]
        df_1h = _make_ohlcv(start_ms, len(h1_closes), TF_MS["1h"], h1_closes)
        df_15m = _make_ohlcv(start_ms, len(h1_closes) * 4, TF_MS["15m"])
        aligned = prepare_strategy_frame(df_1h, df_15m, cfg)
        # Bar 19 (closes at 5h00m -> sees 1H bar 4, strong uptrend) is bullish
        self.assertEqual(int(aligned["regime_1h"].iat[19]), 1)
        # Bar 23 (closes at 6h00m -> sees 1H bar 5 where close=103 < ema_20) must NOT be bullish
        self.assertNotEqual(int(aligned["regime_1h"].iat[23]), 1)

    def test_v2_15m_confirmation_body_and_breakout_filters(self) -> None:
        cfg = BacktestConfig(
            ema_period=3,
            swing_lookback=3,
            pullback_zone_tol=0.005,
            min_body_ratio=0.50,
            atr_sl_mult=0.0,
            sl_buffer=0.001,
            min_risk_pct=0.001,
            max_risk_pct=0.05,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(12):
            ts = start_ms + idx * TF_MS["15m"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "ema_50_15m": 100.1,
                    "atr_15m": 1.0,
                    "regime_1h": 1,
                }
            )
        df = pd.DataFrame(rows)

        # Case 1: Weak body (< 50% of range) -> rejected
        df_weak = df.copy()
        df_weak.loc[10, ["open", "high", "low", "close"]] = [100.4, 102.0, 98.0, 101.0]  # body=0.6, range=4.0 (15%)
        self.assertIsNone(evaluate_signal_at_bar(df_weak, 10, cfg))

        # Case 2: Strong body (>= 50%) but close <= high[t-1] (100.5) -> rejected
        df_nobrk = df.copy()
        df_nobrk.loc[10, ["open", "high", "low", "close"]] = [98.5, 100.6, 98.4, 100.4]  # body=1.9/2.2=86%, close=100.4 <= 100.5
        self.assertIsNone(evaluate_signal_at_bar(df_nobrk, 10, cfg))

        # Case 3: Strong body + pullback to EMA & swing zone + close > high[t-1] -> LONG signal
        df_ok = df.copy()
        df_ok.loc[10, ["open", "high", "low", "close"]] = [99.0, 101.2, 98.0, 101.0]
        sig = evaluate_signal_at_bar(df_ok, 10, cfg)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.side, "LONG")

    def test_daily_trade_cap_and_post_loss_cooldown(self) -> None:
        cfg = BacktestConfig(
            strategy_mode="pullback",
            ema_period=3,
            swing_lookback=3,
            pullback_zone_tol=0.01,
            min_body_ratio=0.50,
            atr_sl_mult=0.0,
            sl_buffer=0.001,
            min_risk_pct=0.001,
            max_risk_pct=0.05,
            max_trades_per_day=1,
            cooldown_bars=4,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(25):
            ts = start_ms + idx * TF_MS["15m"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "ema_50_15m": 100.1,
                    "atr_15m": 0.5,
                    "regime_1h": 1,
                }
            )
        # Bar 5: valid LONG entry (SL ~ 97.9, TP ~ 106.7)
        rows[5]["open"], rows[5]["low"], rows[5]["high"], rows[5]["close"] = 99.0, 98.0, 101.2, 101.0
        # Bar 6: hits SL immediately (low=97.0) -> loss at bar 6
        rows[6]["low"] = 97.0
        # Bar 8: valid LONG setup within cooldown (8 - 6 = 2 <= 4) -> must be skipped
        rows[8]["open"], rows[8]["low"], rows[8]["high"], rows[8]["close"] = 99.0, 98.0, 101.2, 101.0
        # Bar 12: valid LONG setup after cooldown (12 - 6 = 6 > 4), but same UTC day and max_trades_per_day=1 -> must be skipped
        rows[12]["open"], rows[12]["low"], rows[12]["high"], rows[12]["close"] = 99.0, 98.0, 101.2, 101.0

        df = pd.DataFrame(rows)
        trades = simulate_split(df, "BTC/USDT", "in_sample", 0, len(df), cfg)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].outcome, "L")

        # Now allow 2 trades/day: bar 8 is still blocked by cooldown (4 bars), bar 12 should execute
        cfg2 = BacktestConfig(
            strategy_mode="pullback",
            ema_period=3,
            swing_lookback=3,
            pullback_zone_tol=0.01,
            min_body_ratio=0.50,
            atr_sl_mult=0.0,
            sl_buffer=0.001,
            min_risk_pct=0.001,
            max_risk_pct=0.05,
            max_trades_per_day=2,
            cooldown_bars=4,
        )
        trades2 = simulate_split(df, "BTC/USDT", "in_sample", 0, len(df), cfg2)
        self.assertEqual(len(trades2), 2)
        self.assertEqual(trades2[1].entry_time, df["timestamp"].iat[12].strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_atr_sl_buffer_and_min_risk_floor(self) -> None:
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(10):
            ts = start_ms + idx * TF_MS["15m"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "ema_50_15m": 100.1,
                    "atr_15m": 1.0,
                    "regime_1h": 1,
                }
            )
        rows[8]["open"], rows[8]["low"], rows[8]["high"], rows[8]["close"] = 99.9, 99.5, 100.7, 100.6
        df = pd.DataFrame(rows)

        # With atr_sl_mult=0.5, atr=1.0 -> SL is 0.50 lower -> risk is larger than min_risk_pct=0.005
        cfg_atr = BacktestConfig(
            ema_period=3, swing_lookback=3, pullback_zone_tol=0.005,
            atr_sl_mult=0.5, sl_buffer=0.001, min_risk_pct=0.005, max_risk_pct=0.05,
        )
        sig = evaluate_signal_at_bar(df, 8, cfg_atr)
        self.assertIsNotNone(sig)
        self.assertAlmostEqual(sig.sl_price, 99.5 * 0.999 - 0.5, places=6)

        # With high min_risk_pct=0.05 (5%), signal is rejected
        cfg_floor = BacktestConfig(
            ema_period=3, swing_lookback=3, pullback_zone_tol=0.005,
            atr_sl_mult=0.5, sl_buffer=0.001, min_risk_pct=0.05, max_risk_pct=0.10,
        )
        self.assertIsNone(evaluate_signal_at_bar(df, 8, cfg_floor))

    def test_v12_vol_ratio_and_max_risk_cap(self) -> None:
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(10):
            ts = start_ms + idx * TF_MS["15m"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "vol_sma20_15m": 100.0,
                    "ema_50_15m": 100.1,
                    "atr_15m": 0.2,
                    "regime_1h": 1,
                }
            )
        # Valid bar 8 with risk_pct ~ 0.7%
        rows[8]["open"], rows[8]["low"], rows[8]["high"], rows[8]["close"] = 99.9, 99.6, 100.7, 100.6
        df = pd.DataFrame(rows)

        # Low volume (50 < 0.70 * 100) -> rejected
        df_low_vol = df.copy()
        df_low_vol.loc[8, "volume"] = 50.0
        cfg = BacktestConfig(
            ema_period=3, swing_lookback=3, pullback_zone_tol=0.005,
            min_vol_ratio=0.70, atr_sl_mult=0.0, sl_buffer=0.001,
            min_risk_pct=0.004, max_risk_pct=0.02,
        )
        self.assertIsNone(evaluate_signal_at_bar(df_low_vol, 8, cfg))

        # Tighter max_risk_pct=0.005 -> rejected because risk_pct > 0.5%
        cfg_cap = BacktestConfig(
            ema_period=3, swing_lookback=3, pullback_zone_tol=0.005,
            min_vol_ratio=0.70, atr_sl_mult=0.0, sl_buffer=0.001,
            min_risk_pct=0.001, max_risk_pct=0.005,
        )
        self.assertIsNone(evaluate_signal_at_bar(df, 8, cfg_cap))

        # Both pass -> signal emitted
        self.assertIsNotNone(evaluate_signal_at_bar(df, 8, cfg))

    def test_v34_min_adx_1h_filter(self) -> None:
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(10):
            ts = start_ms + idx * TF_MS["15m"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "vol_sma20_15m": 100.0,
                    "ema_50_15m": 100.1,
                    "atr_15m": 0.2,
                    "regime_1h": 1,
                    "adx_1h": 22.0,
                }
            )
        rows[8]["open"], rows[8]["low"], rows[8]["high"], rows[8]["close"] = 99.9, 99.6, 100.7, 100.6
        df = pd.DataFrame(rows)

        cfg = BacktestConfig(
            ema_period=3, swing_lookback=3, pullback_zone_tol=0.005,
            min_adx_1h=18.0, min_vol_ratio=0.70, atr_sl_mult=0.0, sl_buffer=0.001,
            min_risk_pct=0.004, max_risk_pct=0.02,
        )
        self.assertIsNotNone(evaluate_signal_at_bar(df, 8, cfg))

        df_low_adx = df.copy()
        df_low_adx.loc[8, "adx_1h"] = 15.0
        self.assertIsNone(evaluate_signal_at_bar(df_low_adx, 8, cfg))

    def test_breakout_retest_signal_and_tolerance(self) -> None:
        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.004,
            br_min_body_ratio=0.45,
            br_min_adx_1h=15.0,
            br_atr_sl_mult=0.5,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.004,
            br_max_risk_pct=0.05,
            br_tp_r=2.0,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(16):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "atr_1h": 0.5,
                    "adx_1h": 20.0,
                    "regime_4h": 1,
                }
            )
        # Bar 12: confirmed breakout close above prior 4-bar high (100.5)
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 100.2, 102.0, 100.1, 101.8
        # Bar 13: pullback/retest above level (not touching 100.5 * 1.004 = 100.902) -> no signal
        rows[13]["open"], rows[13]["high"], rows[13]["low"], rows[13]["close"] = 101.8, 102.2, 101.2, 101.5
        # Bar 14: clean retest down to 100.4 (<= 100.902) and strong bullish close at 101.6 (> 100.5)
        rows[14]["open"], rows[14]["high"], rows[14]["low"], rows[14]["close"] = 100.6, 101.7, 100.4, 101.6

        df = pd.DataFrame(rows)
        self.assertIsNone(evaluate_breakout_retest_at_bar(df, 13, cfg))
        sig = evaluate_breakout_retest_at_bar(df, 14, cfg)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.side, "LONG")
        self.assertAlmostEqual(sig.tp_price, sig.entry_price + 2.0 * sig.risk_quote, places=6)

    def test_breakout_retest_4h_zero_lookahead(self) -> None:
        cfg = BacktestConfig(strategy_mode="breakout_retest", ema_period=3)
        start_ms = (1_700_000_000_000 // (4 * TF_MS["1h"])) * (4 * TF_MS["1h"])
        # Build 220 hourly bars (55 complete 4H bars): rising first 54 4H bars, sharp crash on 55th 4H bar (hours 216..219)
        closes = [100.0 + i * 0.5 for i in range(216)] + [50.0, 50.0, 50.0, 50.0]
        df_1h = _make_ohlcv(start_ms, len(closes), TF_MS["1h"], closes)
        aligned = prepare_breakout_retest_frame(df_1h, cfg)

        # Hours 216, 217, 218 are inside the 55th 4H bar, which has NOT closed yet -> regime_4h must still be 1
        for idx in (216, 217, 218):
            self.assertEqual(int(aligned["regime_4h"].iat[idx]), 1, f"4H lookahead at 1H idx {idx}")
        # Hour 219 closes at the 4H boundary -> now 55th 4H bar is closed, regime flips out of bullish (to 0)
        self.assertEqual(int(aligned["regime_4h"].iat[219]), 0)

    def test_breakout_retest_split_boundary(self) -> None:
        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.004,
            br_min_body_ratio=0.45,
            br_min_adx_1h=15.0,
            br_atr_sl_mult=0.5,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.004,
            br_max_risk_pct=0.05,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(18):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "atr_1h": 0.5,
                    "adx_1h": 20.0,
                    "regime_4h": 1 if idx >= 12 else 0,
                }
            )
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 100.2, 102.0, 100.1, 101.8
        rows[13]["open"], rows[13]["high"], rows[13]["low"], rows[13]["close"] = 100.6, 101.7, 100.4, 101.6
        # Keep bars 14..17 flat inside SL/TP so trade closes at split_idx=16 (bar 15)
        for idx in (14, 15, 16, 17):
            rows[idx]["open"], rows[idx]["high"], rows[idx]["low"], rows[idx]["close"] = 101.5, 101.8, 101.2, 101.4

        df = pd.DataFrame(rows)
        trades = simulate_split(df, "BTC/USDT", "in_sample", 0, 16, cfg)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].exit_reason, "SPLIT_BOUNDARY")
        self.assertEqual(trades[0].exit_time, df["timestamp"].iat[15].strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_fix1_and_fix2_defaults_and_min_risk_floor(self) -> None:
        default_cfg = BacktestConfig()
        self.assertEqual(default_cfg.strategy_mode, "breakout_retest")
        self.assertAlmostEqual(default_cfg.br_min_risk_pct, 0.0070, places=6)

        # Bar with risk < 0.70% (e.g. ~0.35%) must be rejected under br_min_risk_pct=0.0070
        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.004,
            br_min_body_ratio=0.45,
            br_min_adx_1h=15.0,
            br_atr_sl_mult=0.0,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.0070,
            br_max_risk_pct=0.0300,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(16):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "atr_1h": 0.1,
                    "adx_1h": 20.0,
                    "regime_4h": 1,
                }
            )
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 100.2, 100.9, 100.1, 100.7
        # Retest at 100.5, close at 100.75 -> risk ~ (100.75 - 100.5*0.999)/100.75 = 0.35% < 0.70%
        rows[14]["open"], rows[14]["high"], rows[14]["low"], rows[14]["close"] = 100.55, 100.8, 100.50, 100.75
        df = pd.DataFrame(rows)
        self.assertIsNone(evaluate_breakout_retest_at_bar(df, 14, cfg))

    def test_universe_and_breakout_retest_quality_filters(self) -> None:
        default_cfg = BacktestConfig()
        self.assertNotIn("ETH/USDT", default_cfg.coins)
        self.assertEqual(default_cfg.coins, ("BTC/USDT", "SOL/USDT", "BNB/USDT", "LINK/USDT", "AVAX/USDT", "XRP/USDT"))
        self.assertGreaterEqual(default_cfg.br_min_risk_pct, 0.0070)
        self.assertAlmostEqual(default_cfg.fee_rate, 0.0005, places=6)
        self.assertAlmostEqual(default_cfg.slippage_rate, 0.0002, places=6)

        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.004,
            br_retest_max_pen=0.006,
            br_min_body_ratio=0.45,
            br_breakout_min_body_ratio=0.45,
            br_require_ema50_1h=True,
            br_allow_short=True,
            br_min_adx_1h=15.0,
            br_atr_sl_mult=0.5,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.004,
            br_max_risk_pct=0.05,
            br_tp_r=2.0,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(16):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "atr_1h": 0.5,
                    "adx_1h": 20.0,
                    "ema_50_1h": 100.0,
                    "regime_4h": 1,
                }
            )
        # Valid breakout at bar 12 and valid retest at bar 14
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 100.2, 102.0, 100.1, 101.8
        rows[14]["open"], rows[14]["high"], rows[14]["low"], rows[14]["close"] = 100.6, 101.7, 100.4, 101.6
        df_ok = pd.DataFrame(rows)
        self.assertIsNotNone(evaluate_breakout_retest_at_bar(df_ok, 14, cfg))

        # 1) Weak breakout candle body (< 0.45) at bar 12 -> rejected
        df_weak_bo = df_ok.copy()
        df_weak_bo.loc[12, ["open", "high", "low", "close"]] = [101.5, 103.5, 100.0, 101.8]  # body=0.3/3.5=8.6%
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_weak_bo, 14, cfg))

        # 2) Deep retest penetration below lvl * (1 - 0.006) = 99.897 -> rejected
        df_deep_pen = df_ok.copy()
        df_deep_pen.loc[14, ["open", "high", "low", "close"]] = [100.6, 101.7, 99.5, 101.6]
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_deep_pen, 14, cfg))

        # 3) Close below 1H EMA50 for LONG -> rejected
        df_below_ema = df_ok.copy()
        df_below_ema.loc[14, "ema_50_1h"] = 102.0
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_below_ema, 14, cfg))

    def test_breakout_retest_short_quality_filters(self) -> None:
        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.004,
            br_retest_max_pen=0.006,
            br_min_body_ratio=0.45,
            br_breakout_min_body_ratio=0.45,
            br_require_ema50_1h=True,
            br_allow_short=True,
            br_min_adx_1h=15.0,
            br_atr_sl_mult=0.5,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.004,
            br_max_risk_pct=0.05,
            br_tp_r=2.0,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(16):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 99.8,
                    "volume": 100.0,
                    "atr_1h": 0.5,
                    "adx_1h": 20.0,
                    "ema_50_1h": 100.0,
                    "regime_4h": -1,
                }
            )
        # Bar 12: strong bearish breakout below prior 4-bar low (99.5)
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 99.8, 99.9, 98.0, 98.2
        # Bar 14: clean retest up to 99.6 (>= 99.5*(1-0.004)=99.102, <= 99.5*(1+0.006)=100.097) and bearish close 98.4
        rows[14]["open"], rows[14]["high"], rows[14]["low"], rows[14]["close"] = 99.4, 99.6, 98.3, 98.4
        df_ok = pd.DataFrame(rows)
        sig = evaluate_breakout_retest_at_bar(df_ok, 14, cfg)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.side, "SHORT")

        # 1) Weak/bullish breakout candle body at bar 12 -> rejected
        df_weak_bo = df_ok.copy()
        df_weak_bo.loc[12, ["open", "high", "low", "close"]] = [98.5, 100.0, 97.0, 98.2]
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_weak_bo, 14, cfg))

        # 2) Deep retest penetration above lvl * (1 + 0.006) = 100.097 -> rejected
        df_deep_pen = df_ok.copy()
        df_deep_pen.loc[14, ["open", "high", "low", "close"]] = [99.4, 100.5, 98.3, 98.4]
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_deep_pen, 14, cfg))

        # 3) Close above 1H EMA50 for SHORT -> rejected
        df_above_ema = df_ok.copy()
        df_above_ema.loc[14, "ema_50_1h"] = 98.0
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_above_ema, 14, cfg))

    def test_report_header_uses_dynamic_coin_count(self) -> None:
        from backtester.report import build_markdown_report

        cfg = BacktestConfig()
        m_in = compute_metrics([], f"COMBINED ({len(cfg.coins)} Coins)", "in_sample", 100.0)
        m_out = compute_metrics([], f"COMBINED ({len(cfg.coins)} Coins)", "out_of_sample", 60.0)
        md = build_markdown_report(
            cfg=cfg,
            data_summaries=[],
            per_coin_metrics={"in_sample": [], "out_of_sample": []},
            combined_metrics={"in_sample": m_in, "out_of_sample": m_out},
            split_info={"min_ms": 0, "split_ms": 1000, "max_ms": 2000, "in_sample_days": 100.0, "out_sample_days": 60.0},
        )
        self.assertIn("Combined 6 Coins", md)
        self.assertIn("6-coin total", md)
        self.assertNotIn("3 Coins", md)

    def test_iter14_chandelier_trail_and_long_only(self) -> None:
        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.006,
            br_retest_max_pen=0.006,
            br_min_body_ratio=0.45,
            br_breakout_min_body_ratio=0.45,
            br_require_ema50_1h=False,
            br_allow_short=False,
            br_min_adx_1h=15.0,
            br_atr_sl_mult=0.5,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.004,
            br_max_risk_pct=0.05,
            br_tp_r=8.0,
            br_trail_atr_mult=2.5,
            br_trail_activate_r=1.0,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(18):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "atr_1h": 0.5,
                    "adx_1h": 20.0,
                    "regime_4h": 1,
                }
            )
        # Bar 12: breakout, Bar 13: retest entry at 101.6 (SL ~ 100.4*0.999 - 0.25 = 100.05, risk ~ 1.55)
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 100.2, 102.0, 100.1, 101.8
        rows[13]["open"], rows[13]["high"], rows[13]["low"], rows[13]["close"] = 100.6, 101.7, 100.4, 101.6
        # Bar 14: rallies to 105.0 (> +2R) -> activates trail AFTER bar 14 closes: new_sl = 105.0 - 2.5*0.5 = 103.75
        rows[14]["open"], rows[14]["high"], rows[14]["low"], rows[14]["close"] = 101.6, 105.0, 101.5, 104.5
        # Bar 15: dips to 103.5 -> hits trailed SL at 103.75 (positive Gross R > +1.0R!)
        rows[15]["open"], rows[15]["high"], rows[15]["low"], rows[15]["close"] = 104.5, 104.6, 103.5, 103.8

        df = pd.DataFrame(rows)
        trades = simulate_split(df, "BTC/USDT", "in_sample", 0, len(df), cfg)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].outcome, "W")
        self.assertGreater(trades[0].gross_r, 1.0)
        self.assertEqual(trades[0].exit_reason, "SL")

        # Verify br_allow_short=False blocks SHORT signals
        df_short = df.copy()
        df_short["regime_4h"] = -1
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_short, 13, cfg))

    def test_breakout_retest_min_rsi_1h_filter(self) -> None:
        cfg = BacktestConfig(
            strategy_mode="breakout_retest",
            ema_period=3,
            br_lookback=4,
            br_retest_window=4,
            br_retest_tol=0.006,
            br_retest_max_pen=0.006,
            br_min_body_ratio=0.45,
            br_breakout_min_body_ratio=0.45,
            br_require_ema50_1h=False,
            br_min_adx_1h=15.0,
            br_min_rsi_1h=58.0,
            br_atr_sl_mult=0.5,
            br_sl_buffer=0.001,
            br_min_risk_pct=0.004,
            br_max_risk_pct=0.05,
        )
        start_ms = (1_700_000_000_000 // (24 * TF_MS["1h"])) * (24 * TF_MS["1h"])
        rows = []
        for idx in range(16):
            ts = start_ms + idx * TF_MS["1h"]
            rows.append(
                {
                    "open_time_ms": ts,
                    "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                    "open": 100.0,
                    "high": 100.5,
                    "low": 99.5,
                    "close": 100.2,
                    "volume": 100.0,
                    "atr_1h": 0.5,
                    "adx_1h": 20.0,
                    "rsi_1h": 62.0,
                    "regime_4h": 1,
                }
            )
        rows[12]["open"], rows[12]["high"], rows[12]["low"], rows[12]["close"] = 100.2, 102.0, 100.1, 101.8
        rows[13]["open"], rows[13]["high"], rows[13]["low"], rows[13]["close"] = 100.6, 101.7, 100.4, 101.6
        df_ok = pd.DataFrame(rows)
        self.assertIsNotNone(evaluate_breakout_retest_at_bar(df_ok, 13, cfg))

        df_weak_rsi = df_ok.copy()
        df_weak_rsi.loc[13, "rsi_1h"] = 55.0
        self.assertIsNone(evaluate_breakout_retest_at_bar(df_weak_rsi, 13, cfg))


if __name__ == "__main__":
    unittest.main()
