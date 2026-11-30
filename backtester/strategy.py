"""Zero-lookahead multi-timeframe trend-pullback strategy."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import BacktestConfig
from .data_loader import TF_MS


@dataclass(frozen=True)
class Signal:
    """Deterministic trade entry signal evaluated at a closed 15m candle."""

    bar_index: int
    side: str          # "LONG" or "SHORT"
    entry_price: float
    sl_price: float
    tp_price: float
    risk_quote: float


def compute_ema(series: pd.Series, period: int) -> pd.Series:
    """Standard exponential moving average using only past/current closed bars."""
    return series.ewm(span=period, adjust=False).mean()


def compute_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Wilder-style Relative Strength Index using only past/current closed bars."""
    delta = series.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


def compute_atr(df: pd.DataFrame, period: int) -> pd.Series:
    """Average True Range using only past and current closed bars."""
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.rolling(period, min_periods=period).mean()


def compute_adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average Directional Index using only past and current closed bars."""
    high, low, close = df["high"], df["low"], df["close"]
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, adjust=False).mean()
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    return dx.ewm(alpha=1.0 / period, adjust=False).mean()


def prepare_strategy_frame(
    df_1h: pd.DataFrame,
    df_15m: pd.DataFrame,
    cfg: BacktestConfig,
) -> pd.DataFrame:
    """Compute 1H trend regime and align strictly closed 1H bars onto 15m bars."""
    h1 = df_1h.sort_values("open_time_ms").reset_index(drop=True).copy()
    h1["ema_50_1h"] = compute_ema(h1["close"], cfg.ema_period)
    h1["ema_20_1h"] = compute_ema(h1["close"], cfg.fast_ema_period)
    h1["ema_50_1h_prev"] = h1["ema_50_1h"].shift(1)
    h1["adx_1h"] = compute_adx(h1, cfg.adx_period)
    h1["trend_close_ms"] = h1["open_time_ms"] + TF_MS[cfg.trend_tf]

    bullish_1h = (
        (h1["close"] > h1["ema_50_1h"])
        & (h1["close"] > h1["ema_20_1h"])
        & (h1["ema_20_1h"] > h1["ema_50_1h"])
        & (h1["ema_50_1h"] > h1["ema_50_1h_prev"])
    )
    bearish_1h = (
        (h1["close"] < h1["ema_50_1h"])
        & (h1["close"] < h1["ema_20_1h"])
        & (h1["ema_20_1h"] < h1["ema_50_1h"])
        & (h1["ema_50_1h"] < h1["ema_50_1h_prev"])
    )
    h1["regime_1h"] = np.where(bullish_1h, 1, np.where(bearish_1h, -1, 0))
    # Ensure warmup bars are treated as neutral
    h1_warmup = max(cfg.ema_period, cfg.fast_ema_period)
    h1.loc[h1.index < h1_warmup, "regime_1h"] = 0

    m15 = df_15m.sort_values("open_time_ms").reset_index(drop=True).copy()
    m15["ema_50_15m"] = compute_ema(m15["close"], cfg.ema_period)
    m15["atr_15m"] = compute_atr(m15, cfg.atr_period)
    m15["vol_sma20_15m"] = m15["volume"].rolling(20, min_periods=20).mean()
    m15["exec_close_ms"] = m15["open_time_ms"] + TF_MS[cfg.exec_tf]

    # Strict zero-lookahead alignment:
    # At 15m candle close (exec_close_ms), only 1H candles with trend_close_ms <= exec_close_ms are closed.
    aligned = pd.merge_asof(
        m15,
        h1[["trend_close_ms", "regime_1h", "ema_50_1h", "ema_20_1h", "adx_1h"]],
        left_on="exec_close_ms",
        right_on="trend_close_ms",
        direction="backward",
    )
    aligned["regime_1h"] = aligned["regime_1h"].fillna(0).astype(int)
    return aligned


def evaluate_signal_at_bar(df: pd.DataFrame, i: int, cfg: BacktestConfig) -> Signal | None:
    """Evaluate entry trigger at closed 15m bar i using only bars <= i."""
    warmup = max(cfg.ema_period, cfg.swing_lookback + 1)
    if i < warmup:
        return None

    regime = int(df["regime_1h"].iat[i])
    if regime == 0:
        return None

    if cfg.min_adx_1h > 0 and "adx_1h" in df.columns:
        adx_val = df["adx_1h"].iat[i]
        if pd.isna(adx_val) or float(adx_val) < cfg.min_adx_1h:
            return None

    open_i = float(df["open"].iat[i])
    high_i = float(df["high"].iat[i])
    low_i = float(df["low"].iat[i])
    close_i = float(df["close"].iat[i])
    ema_i = float(df["ema_50_15m"].iat[i])

    candle_range = high_i - low_i
    if candle_range <= 0:
        return None
    body_ratio = abs(close_i - open_i) / candle_range
    if body_ratio < cfg.min_body_ratio:
        return None

    if cfg.min_vol_ratio > 0 and "vol_sma20_15m" in df.columns:
        vol_sma = df["vol_sma20_15m"].iat[i]
        if pd.isna(vol_sma) or float(df["volume"].iat[i]) < cfg.min_vol_ratio * float(vol_sma):
            return None

    atr_i = 0.0
    if "atr_15m" in df.columns:
        raw_atr = df["atr_15m"].iat[i]
        if pd.notna(raw_atr):
            atr_i = float(raw_atr)

    low_prev = float(df["low"].iat[i - 1])
    high_prev = float(df["high"].iat[i - 1])

    prior_lows = df["low"].iloc[i - cfg.swing_lookback : i]
    prior_highs = df["high"].iloc[i - cfg.swing_lookback : i]
    prior_swing_low = float(prior_lows.min())
    prior_swing_high = float(prior_highs.max())

    if regime == 1:
        touched_ema = low_i <= ema_i
        touched_swing_zone = low_i <= prior_swing_low * (1.0 + cfg.pullback_zone_tol)
        bullish_confirm = (close_i > open_i) and (close_i > ema_i) and (close_i > high_prev)

        if touched_ema and touched_swing_zone and bullish_confirm:
            pullback_low = float(df["low"].iloc[i - cfg.swing_lookback : i + 1].min())
            sl_price = pullback_low * (1.0 - cfg.sl_buffer) - cfg.atr_sl_mult * atr_i
            risk = close_i - sl_price
            risk_pct = risk / close_i
            if risk <= 0 or risk_pct < cfg.min_risk_pct or (cfg.max_risk_pct > 0 and risk_pct > cfg.max_risk_pct):
                return None
            tp_price = close_i + cfg.tp_r * risk
            return Signal(
                bar_index=i,
                side="LONG",
                entry_price=close_i,
                sl_price=sl_price,
                tp_price=tp_price,
                risk_quote=risk,
            )

    elif regime == -1:
        touched_ema = high_i >= ema_i
        touched_swing_zone = high_i >= prior_swing_high * (1.0 - cfg.pullback_zone_tol)
        bearish_confirm = (close_i < open_i) and (close_i < ema_i) and (close_i < low_prev)

        if touched_ema and touched_swing_zone and bearish_confirm:
            pullback_high = float(df["high"].iloc[i - cfg.swing_lookback : i + 1].max())
            sl_price = pullback_high * (1.0 + cfg.sl_buffer) + cfg.atr_sl_mult * atr_i
            risk = sl_price - close_i
            risk_pct = risk / close_i
            if risk <= 0 or risk_pct < cfg.min_risk_pct or (cfg.max_risk_pct > 0 and risk_pct > cfg.max_risk_pct):
                return None
            tp_price = close_i - cfg.tp_r * risk
            return Signal(
                bar_index=i,
                side="SHORT",
                entry_price=close_i,
                sl_price=sl_price,
                tp_price=tp_price,
                risk_quote=risk,
            )

    return None


def resample_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    """Resample 1H candles into strictly complete 4H candles."""
    df = df_1h.sort_values("open_time_ms").reset_index(drop=True).copy()
    bucket_ms = 4 * TF_MS["1h"]
    df["bucket_4h"] = (df["open_time_ms"] // bucket_ms) * bucket_ms
    agg = df.groupby("bucket_4h", as_index=False).agg(
        open_time_ms=("bucket_4h", "first"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        bar_count=("open_time_ms", "count"),
    )
    agg = agg[agg["bar_count"] == 4].drop(columns=["bar_count"]).sort_values("open_time_ms").reset_index(drop=True)
    agg["trend_close_ms"] = agg["open_time_ms"] + bucket_ms
    agg["ema_20_4h"] = compute_ema(agg["close"], 20)
    agg["ema_50_4h"] = compute_ema(agg["close"], 50)
    agg["ema_50_4h_prev"] = agg["ema_50_4h"].shift(1)
    bull_4h = (agg["ema_20_4h"] > agg["ema_50_4h"]) & (agg["ema_50_4h"] > agg["ema_50_4h_prev"])
    bear_4h = (agg["ema_20_4h"] < agg["ema_50_4h"]) & (agg["ema_50_4h"] < agg["ema_50_4h_prev"])
    agg["regime_4h"] = np.where(bull_4h, 1, np.where(bear_4h, -1, 0))
    agg.loc[agg.index < 50, "regime_4h"] = 0
    return agg


def prepare_breakout_retest_frame(df_1h: pd.DataFrame, cfg: BacktestConfig) -> pd.DataFrame:
    """Align strictly closed 4H trend regime onto 1H execution candles."""
    h4 = resample_4h(df_1h)
    h1 = df_1h.sort_values("open_time_ms").reset_index(drop=True).copy()
    h1["ema_50_1h"] = compute_ema(h1["close"], cfg.ema_period)
    h1["atr_1h"] = compute_atr(h1, cfg.atr_period)
    h1["adx_1h"] = compute_adx(h1, cfg.adx_period)
    h1["rsi_1h"] = compute_rsi(h1["close"], cfg.rsi_period)
    h1["exec_close_ms"] = h1["open_time_ms"] + TF_MS["1h"]

    aligned = pd.merge_asof(
        h1,
        h4[["trend_close_ms", "regime_4h", "ema_20_4h", "ema_50_4h"]],
        left_on="exec_close_ms",
        right_on="trend_close_ms",
        direction="backward",
    )
    aligned["regime_4h"] = aligned["regime_4h"].fillna(0).astype(int)
    return aligned


def evaluate_breakout_retest_at_bar(df: pd.DataFrame, i: int, cfg: BacktestConfig) -> Signal | None:
    """Evaluate 1H breakout-retest signal at closed bar i using only bars <= i."""
    warmup = max(cfg.ema_period, cfg.br_lookback + cfg.br_retest_window + 2)
    if i < warmup:
        return None

    regime = int(df["regime_4h"].iat[i])
    if regime == 0:
        return None
    if regime == -1 and not cfg.br_allow_short:
        return None

    if cfg.br_min_adx_1h > 0 and "adx_1h" in df.columns:
        adx_val = df["adx_1h"].iat[i]
        if pd.isna(adx_val) or float(adx_val) < cfg.br_min_adx_1h:
            return None

    if cfg.br_min_rsi_1h > 0 and "rsi_1h" in df.columns:
        rsi_val = df["rsi_1h"].iat[i]
        if pd.isna(rsi_val):
            return None
        if regime == 1 and float(rsi_val) < cfg.br_min_rsi_1h:
            return None
        if regime == -1 and float(rsi_val) > (100.0 - cfg.br_min_rsi_1h):
            return None

    o = float(df["open"].iat[i])
    h = float(df["high"].iat[i])
    l = float(df["low"].iat[i])
    c = float(df["close"].iat[i])
    if cfg.br_require_ema50_1h and "ema_50_1h" in df.columns:
        ema50_val = df["ema_50_1h"].iat[i]
        if pd.isna(ema50_val):
            return None
        if regime == 1 and c <= float(ema50_val):
            return None
        if regime == -1 and c >= float(ema50_val):
            return None

    if h <= l or abs(c - o) / (h - l) < cfg.br_min_body_ratio:
        return None

    raw_atr = df["atr_1h"].iat[i] if "atr_1h" in df.columns else np.nan
    if pd.isna(raw_atr):
        return None
    atr = float(raw_atr)

    for b in range(i - 1, max(cfg.br_lookback, i - cfg.br_retest_window - 1), -1):
        if regime == 1:
            lvl = float(df["high"].iloc[b - cfg.br_lookback : b].max())
            if float(df["close"].iat[b]) > lvl and float(df["close"].iat[b - 1]) <= lvl:
                if cfg.br_breakout_min_body_ratio > 0:
                    bo_o = float(df["open"].iat[b])
                    bo_h = float(df["high"].iat[b])
                    bo_l = float(df["low"].iat[b])
                    bo_c = float(df["close"].iat[b])
                    if bo_h <= bo_l or (bo_c - bo_o) / (bo_h - bo_l) < cfg.br_breakout_min_body_ratio:
                        break
                if (
                    l <= lvl * (1.0 + cfg.br_retest_tol)
                    and l >= lvl * (1.0 - cfg.br_retest_max_pen)
                    and c > lvl
                    and c > o
                ):
                    sl_price = min(l, lvl) * (1.0 - cfg.br_sl_buffer) - cfg.br_atr_sl_mult * atr
                    risk = c - sl_price
                    risk_pct = risk / c
                    if risk > 0 and cfg.br_min_risk_pct <= risk_pct <= cfg.br_max_risk_pct:
                        return Signal(
                            bar_index=i,
                            side="LONG",
                            entry_price=c,
                            sl_price=sl_price,
                            tp_price=c + cfg.br_tp_r * risk,
                            risk_quote=risk,
                        )
                break
        elif regime == -1:
            lvl = float(df["low"].iloc[b - cfg.br_lookback : b].min())
            if float(df["close"].iat[b]) < lvl and float(df["close"].iat[b - 1]) >= lvl:
                if cfg.br_breakout_min_body_ratio > 0:
                    bo_o = float(df["open"].iat[b])
                    bo_h = float(df["high"].iat[b])
                    bo_l = float(df["low"].iat[b])
                    bo_c = float(df["close"].iat[b])
                    if bo_h <= bo_l or (bo_o - bo_c) / (bo_h - bo_l) < cfg.br_breakout_min_body_ratio:
                        break
                if (
                    h >= lvl * (1.0 - cfg.br_retest_tol)
                    and h <= lvl * (1.0 + cfg.br_retest_max_pen)
                    and c < lvl
                    and c < o
                ):
                    sl_price = max(h, lvl) * (1.0 + cfg.br_sl_buffer) + cfg.br_atr_sl_mult * atr
                    risk = sl_price - c
                    risk_pct = risk / c
                    if risk > 0 and cfg.br_min_risk_pct <= risk_pct <= cfg.br_max_risk_pct:
                        return Signal(
                            bar_index=i,
                            side="SHORT",
                            entry_price=c,
                            sl_price=sl_price,
                            tp_price=c - cfg.br_tp_r * risk,
                            risk_quote=risk,
                        )
                break

    return None
