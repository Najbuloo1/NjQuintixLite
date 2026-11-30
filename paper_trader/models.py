"""Definitions for the 3 locked LONG-only breakout-retest paper-trading models."""

from __future__ import annotations

from dataclasses import dataclass

from backtester.config import BacktestConfig

from .env import PaperTraderSettings

COINS_6: tuple[str, ...] = (
    "BTC/USDT",
    "SOL/USDT",
    "BNB/USDT",
    "LINK/USDT",
    "AVAX/USDT",
    "XRP/USDT",
)


@dataclass(frozen=True)
class ModelSpec:
    """Immutable specification of one paper-trading model sleeve."""

    key: str
    display_name: str
    role: str
    risk_weight: float
    trail_rule_desc: str
    config: BacktestConfig


def build_model_specs(settings: PaperTraderSettings) -> list[ModelSpec]:
    """Instantiate the 3 locked LONG-only breakout-retest models."""
    return [
        ModelSpec(
            key="combo2",
            display_name="combo2",
            role="Primary Core",
            risk_weight=settings.risk_weight_combo2,
            trail_rule_desc="TP 8.0R | 2.40*ATR trail @ +1.0R | RSI_1H >= 58",
            config=BacktestConfig(
                coins=COINS_6,
                strategy_mode="breakout_retest",
                br_lookback=16,
                br_retest_window=14,
                br_retest_tol=0.0060,
                br_retest_max_pen=0.0060,
                br_min_body_ratio=0.45,
                br_breakout_min_body_ratio=0.45,
                br_require_ema50_1h=True,
                br_allow_short=False,
                br_min_adx_1h=15.0,
                br_min_rsi_1h=58.0,
                br_atr_sl_mult=0.50,
                br_sl_buffer=0.0010,
                br_min_risk_pct=0.0070,
                br_max_risk_pct=0.0300,
                br_tp_r=8.00,
                br_trail_atr_mult=2.40,
                br_trail_activate_r=1.00,
                br_max_trades_per_day=2,
                br_cooldown_bars=2,
            ),
        ),
        ModelSpec(
            key="runner",
            display_name="diag_trail3.5 + RSI>=58",
            role="Runner Sleeve",
            risk_weight=settings.risk_weight_runner,
            trail_rule_desc="TP 8.0R | 3.50*ATR trail @ +2.5R | RSI_1H >= 58",
            config=BacktestConfig(
                coins=COINS_6,
                strategy_mode="breakout_retest",
                br_lookback=16,
                br_retest_window=14,
                br_retest_tol=0.0060,
                br_retest_max_pen=0.0060,
                br_min_body_ratio=0.45,
                br_breakout_min_body_ratio=0.45,
                br_require_ema50_1h=True,
                br_allow_short=False,
                br_min_adx_1h=15.0,
                br_min_rsi_1h=58.0,
                br_atr_sl_mult=0.50,
                br_sl_buffer=0.0010,
                br_min_risk_pct=0.0070,
                br_max_risk_pct=0.0300,
                br_tp_r=8.00,
                br_trail_atr_mult=3.50,
                br_trail_activate_r=2.50,
                br_max_trades_per_day=2,
                br_cooldown_bars=2,
            ),
        ),
        ModelSpec(
            key="ctrl_02",
            display_name="ctrl_02",
            role="Control Reference",
            risk_weight=settings.risk_weight_ctrl02,
            trail_rule_desc="TP 8.0R | 2.50*ATR trail @ +1.0R | No RSI filter",
            config=BacktestConfig(
                coins=COINS_6,
                strategy_mode="breakout_retest",
                br_lookback=16,
                br_retest_window=14,
                br_retest_tol=0.0060,
                br_retest_max_pen=0.0060,
                br_min_body_ratio=0.45,
                br_breakout_min_body_ratio=0.45,
                br_require_ema50_1h=True,
                br_allow_short=False,
                br_min_adx_1h=15.0,
                br_min_rsi_1h=0.0,
                br_atr_sl_mult=0.50,
                br_sl_buffer=0.0010,
                br_min_risk_pct=0.0070,
                br_max_risk_pct=0.0300,
                br_tp_r=8.00,
                br_trail_atr_mult=2.50,
                br_trail_activate_r=1.00,
                br_max_trades_per_day=2,
                br_cooldown_bars=2,
            ),
        ),
    ]
