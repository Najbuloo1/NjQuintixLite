"""Deterministic configuration for the crypto backtester."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BacktestConfig:
    """Immutable strategy, data, and execution parameters."""

    coins: tuple[str, ...] = ("BTC/USDT", "SOL/USDT", "BNB/USDT", "LINK/USDT", "AVAX/USDT", "XRP/USDT")
    trend_tf: str = "1h"
    exec_tf: str = "15m"
    history_days: int = 185
    train_ratio: float = 0.60
    strategy_mode: str = "breakout_retest"  # Primary: "breakout_retest" (1H/4H) or "pullback"

    # Pullback (v34) parameters — locked from In-Sample search
    ema_period: int = 50
    fast_ema_period: int = 20
    adx_period: int = 14
    min_adx_1h: float = 18.0
    swing_lookback: int = 20
    pullback_zone_tol: float = 0.0040
    min_body_ratio: float = 0.50
    min_vol_ratio: float = 0.70
    atr_period: int = 14
    atr_sl_mult: float = 0.35
    sl_buffer: float = 0.0010
    min_risk_pct: float = 0.0045
    max_risk_pct: float = 0.0100
    tp_r: float = 2.10
    max_trades_per_day: int = 4
    cooldown_bars: int = 2

    # Breakout-Retest (1H execution + 4H trend, iter14) parameters — locked from In-Sample search
    br_lookback: int = 16
    br_retest_window: int = 14
    br_retest_tol: float = 0.0060
    br_retest_max_pen: float = 0.0060
    br_min_body_ratio: float = 0.45
    br_breakout_min_body_ratio: float = 0.45
    br_require_ema50_1h: bool = True
    br_allow_short: bool = False
    br_min_adx_1h: float = 15.0
    rsi_period: int = 14
    br_min_rsi_1h: float = 58.0
    br_atr_sl_mult: float = 0.50
    br_sl_buffer: float = 0.0010
    br_min_risk_pct: float = 0.0070
    br_max_risk_pct: float = 0.0300
    br_tp_r: float = 8.00
    br_trail_atr_mult: float = 2.40
    br_trail_activate_r: float = 1.00
    br_max_trades_per_day: int = 2
    br_cooldown_bars: int = 2

    # Fee & slippage per side (entry and exit)
    fee_rate: float = 0.0005       # 0.05% per side
    slippage_rate: float = 0.0002  # 0.02% per side

    # Paths
    data_dir: Path = Path("data")
    reports_dir: Path = Path("reports")

    # Realistic risk-adjusted target benchmarks for reporting
    target_trades_per_30d_low: float = 20.0
    target_trades_per_30d_high: float = 45.0
    target_win_rate_pct: float = 42.0
    target_win_net_r: float = 1.70
    target_avg_net_r: float = 0.10
    target_max_dd_r: float = 15.0
    target_max_loss_streak: int = 8
