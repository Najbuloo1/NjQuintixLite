"""Bar-by-bar simulation engine with conservative intrabar fills and R-unit accounting."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .config import BacktestConfig
from .strategy import (
    Signal,
    evaluate_breakout_retest_at_bar,
    evaluate_signal_at_bar,
    prepare_breakout_retest_frame,
    prepare_strategy_frame,
)


@dataclass(frozen=True)
class TradeRecord:
    """Single closed trade with full R-unit and fee/slippage breakdown."""

    trade_id: int
    split: str
    coin: str
    side: str
    entry_time: str
    exit_time: str
    entry_price: float
    sl_price: float
    tp_price: float
    exit_price: float
    gross_r: float
    fee_r: float
    net_r: float
    outcome: str       # "W" or "L"
    exit_reason: str   # "TP", "SL", or "SPLIT_BOUNDARY"


@dataclass(frozen=True)
class PerformanceMetrics:
    """Aggregated performance summary for a coin or combined portfolio."""

    label: str
    split: str
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    trades_per_30d: float
    avg_gross_r: float
    avg_fee_r: float
    avg_win_net_r: float
    avg_net_r: float
    cum_net_r: float
    max_drawdown_r: float
    longest_losing_streak: int
    boundary_closes: int


def compute_fee_r(
    entry_price: float,
    exit_price: float,
    risk_quote: float,
    fee_rate: float,
    slippage_rate: float,
) -> float:
    """Convert entry + exit fees and slippage into R units."""
    cost_rate_per_side = fee_rate + slippage_rate
    total_cost_quote = (entry_price + exit_price) * cost_rate_per_side
    return total_cost_quote / risk_quote


def check_intrabar_exit(
    side: str,
    high: float,
    low: float,
    sl_price: float,
    tp_price: float,
    tp_r: float,
) -> tuple[float, float, str] | None:
    """
    Check if SL or TP is touched within a candle.
    Conservative rule: if BOTH SL and TP are touched in the same candle, SL hits first.
    Returns (exit_price, gross_r, exit_reason) or None.
    """
    if side == "LONG":
        sl_hit = low <= sl_price
        tp_hit = high >= tp_price
        if sl_hit:
            return sl_price, -1.0, "SL"
        if tp_hit:
            return tp_price, tp_r, "TP"
    else:
        sl_hit = high >= sl_price
        tp_hit = low <= tp_price
        if sl_hit:
            return sl_price, -1.0, "SL"
        if tp_hit:
            return tp_price, tp_r, "TP"
    return None


def simulate_split(
    aligned_df: pd.DataFrame,
    coin: str,
    split_name: str,
    start_idx: int,
    end_idx: int,
    cfg: BacktestConfig,
    starting_trade_id: int = 1,
) -> list[TradeRecord]:
    """
    Simulate trades strictly within [start_idx, end_idx) so no trade ever leaks across splits.
    If a trade is still open on the last bar (end_idx - 1), close it at that bar's close.
    """
    trades: list[TradeRecord] = []
    next_id = starting_trade_id
    active_signal: Signal | None = None
    active_entry_time = ""
    current_sl = 0.0
    peak_price = 0.0
    last_loss_bar_idx: int | None = None
    daily_trade_counts: dict[str, int] = {}

    is_br = cfg.strategy_mode == "breakout_retest"
    tp_r = cfg.br_tp_r if is_br else cfg.tp_r
    cooldown_bars = cfg.br_cooldown_bars if is_br else cfg.cooldown_bars
    max_trades_per_day = cfg.br_max_trades_per_day if is_br else cfg.max_trades_per_day
    trail_atr_mult = cfg.br_trail_atr_mult if is_br else 0.0
    trail_activate_r = cfg.br_trail_activate_r if is_br else 0.0
    eval_fn = evaluate_breakout_retest_at_bar if is_br else evaluate_signal_at_bar

    for i in range(start_idx, end_idx):
        if active_signal is not None:
            high_i = float(aligned_df["high"].iat[i])
            low_i = float(aligned_df["low"].iat[i])
            exit_res = check_intrabar_exit(
                active_signal.side,
                high_i,
                low_i,
                current_sl,
                active_signal.tp_price,
                tp_r,
            )
            if exit_res is not None:
                exit_price, _, reason = exit_res
                if active_signal.side == "LONG":
                    gross_r = (exit_price - active_signal.entry_price) / active_signal.risk_quote
                else:
                    gross_r = (active_signal.entry_price - exit_price) / active_signal.risk_quote
                fee_r = compute_fee_r(
                    active_signal.entry_price,
                    exit_price,
                    active_signal.risk_quote,
                    cfg.fee_rate,
                    cfg.slippage_rate,
                )
                net_r = gross_r - fee_r
                outcome = "W" if net_r > 0 else "L"
                exit_time = aligned_df["timestamp"].iat[i].strftime("%Y-%m-%dT%H:%M:%SZ")
                trades.append(
                    TradeRecord(
                        trade_id=next_id,
                        split=split_name,
                        coin=coin,
                        side=active_signal.side,
                        entry_time=active_entry_time,
                        exit_time=exit_time,
                        entry_price=active_signal.entry_price,
                        sl_price=active_signal.sl_price,
                        tp_price=active_signal.tp_price,
                        exit_price=exit_price,
                        gross_r=gross_r,
                        fee_r=fee_r,
                        net_r=net_r,
                        outcome=outcome,
                        exit_reason=reason,
                    )
                )
                next_id += 1
                if outcome == "L":
                    last_loss_bar_idx = i
                active_signal = None
                active_entry_time = ""
                continue

            # Update trailing stop strictly AFTER bar i closes (applies to bar i+1 onward)
            if trail_atr_mult > 0 and "atr_1h" in aligned_df.columns:
                raw_atr = aligned_df["atr_1h"].iat[i]
                if pd.notna(raw_atr):
                    atr_i = float(raw_atr)
                    if active_signal.side == "LONG":
                        peak_price = max(peak_price, high_i)
                        if (peak_price - active_signal.entry_price) / active_signal.risk_quote >= trail_activate_r:
                            new_sl = peak_price - trail_atr_mult * atr_i
                            if new_sl > current_sl:
                                current_sl = new_sl
                    else:
                        peak_price = min(peak_price, low_i)
                        if (active_signal.entry_price - peak_price) / active_signal.risk_quote >= trail_activate_r:
                            new_sl = peak_price + trail_atr_mult * atr_i
                            if new_sl < current_sl:
                                current_sl = new_sl

            # Still open at the very last bar of the split: close cleanly at split boundary
            if i == end_idx - 1:
                close_i = float(aligned_df["close"].iat[i])
                if active_signal.side == "LONG":
                    gross_r = (close_i - active_signal.entry_price) / active_signal.risk_quote
                else:
                    gross_r = (active_signal.entry_price - close_i) / active_signal.risk_quote
                fee_r = compute_fee_r(
                    active_signal.entry_price,
                    close_i,
                    active_signal.risk_quote,
                    cfg.fee_rate,
                    cfg.slippage_rate,
                )
                net_r = gross_r - fee_r
                outcome = "W" if net_r > 0 else "L"
                exit_time = aligned_df["timestamp"].iat[i].strftime("%Y-%m-%dT%H:%M:%SZ")
                trades.append(
                    TradeRecord(
                        trade_id=next_id,
                        split=split_name,
                        coin=coin,
                        side=active_signal.side,
                        entry_time=active_entry_time,
                        exit_time=exit_time,
                        entry_price=active_signal.entry_price,
                        sl_price=active_signal.sl_price,
                        tp_price=active_signal.tp_price,
                        exit_price=close_i,
                        gross_r=gross_r,
                        fee_r=fee_r,
                        net_r=net_r,
                        outcome=outcome,
                        exit_reason="SPLIT_BOUNDARY",
                    )
                )
                next_id += 1
                active_signal = None
                active_entry_time = ""
            continue

        # Only open a new trade if there is at least 1 subsequent bar in this split to resolve it
        if i >= end_idx - 1:
            continue

        # Post-loss cooldown on execution bars
        if last_loss_bar_idx is not None and (i - last_loss_bar_idx) <= cooldown_bars:
            continue

        # Max trades per coin per UTC calendar day
        entry_day = aligned_df["timestamp"].iat[i].strftime("%Y-%m-%d")
        if max_trades_per_day > 0 and daily_trade_counts.get(entry_day, 0) >= max_trades_per_day:
            continue

        sig = eval_fn(aligned_df, i, cfg)
        if sig is not None:
            active_signal = sig
            current_sl = sig.sl_price
            peak_price = sig.entry_price
            active_entry_time = aligned_df["timestamp"].iat[i].strftime("%Y-%m-%dT%H:%M:%SZ")
            daily_trade_counts[entry_day] = daily_trade_counts.get(entry_day, 0) + 1

    return trades


def compute_metrics(
    trades: list[TradeRecord],
    label: str,
    split: str,
    calendar_days: float,
) -> PerformanceMetrics:
    """Calculate win rate, R-unit averages, max drawdown in R, and losing streak."""
    ordered = sorted(trades, key=lambda t: (t.exit_time, t.entry_time, t.trade_id))
    total = len(ordered)
    if total == 0:
        return PerformanceMetrics(
            label=label,
            split=split,
            total_trades=0,
            wins=0,
            losses=0,
            win_rate_pct=0.0,
            trades_per_30d=0.0,
            avg_gross_r=0.0,
            avg_fee_r=0.0,
            avg_win_net_r=0.0,
            avg_net_r=0.0,
            cum_net_r=0.0,
            max_drawdown_r=0.0,
            longest_losing_streak=0,
            boundary_closes=0,
        )

    wins = sum(1 for t in ordered if t.outcome == "W")
    losses = total - wins
    win_rate_pct = (wins / total) * 100.0
    trades_per_30d = (total / calendar_days) * 30.0 if calendar_days > 0 else 0.0

    avg_gross_r = sum(t.gross_r for t in ordered) / total
    avg_fee_r = sum(t.fee_r for t in ordered) / total
    win_trades = [t for t in ordered if t.outcome == "W"]
    avg_win_net_r = sum(t.net_r for t in win_trades) / len(win_trades) if win_trades else 0.0
    avg_net_r = sum(t.net_r for t in ordered) / total
    cum_net_r = sum(t.net_r for t in ordered)

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    cur_streak = 0
    max_streak = 0

    for t in ordered:
        equity += t.net_r
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

        if t.outcome == "L":
            cur_streak += 1
            if cur_streak > max_streak:
                max_streak = cur_streak
        else:
            cur_streak = 0

    boundary_closes = sum(1 for t in ordered if t.exit_reason == "SPLIT_BOUNDARY")

    return PerformanceMetrics(
        label=label,
        split=split,
        total_trades=total,
        wins=wins,
        losses=losses,
        win_rate_pct=win_rate_pct,
        trades_per_30d=trades_per_30d,
        avg_gross_r=avg_gross_r,
        avg_fee_r=avg_fee_r,
        avg_win_net_r=avg_win_net_r,
        avg_net_r=avg_net_r,
        cum_net_r=cum_net_r,
        max_drawdown_r=max_dd,
        longest_losing_streak=max_streak,
        boundary_closes=boundary_closes,
    )


def compute_chronological_split_ms(
    coin_15m_frames: dict[str, pd.DataFrame],
    train_ratio: float,
) -> tuple[int, int, int]:
    """Compute a shared chronological split timestamp across all coins."""
    min_ms = max(int(df["open_time_ms"].min()) for df in coin_15m_frames.values())
    max_ms = min(int(df["open_time_ms"].max()) for df in coin_15m_frames.values())
    split_ms = min_ms + int((max_ms - min_ms) * train_ratio)
    return min_ms, split_ms, max_ms


def run_backtest_all_coins(
    data_by_coin: dict[str, tuple[pd.DataFrame, pd.DataFrame]],
    cfg: BacktestConfig,
):
    """Run In-Sample and Out-of-Sample backtests across all configured coins."""
    frames_15m = {coin: pair[1] for coin, pair in data_by_coin.items()}
    min_ms, split_ms, max_ms = compute_chronological_split_ms(frames_15m, cfg.train_ratio)

    in_sample_days = (split_ms - min_ms) / (1000 * 60 * 60 * 24)
    out_sample_days = (max_ms - split_ms) / (1000 * 60 * 60 * 24)

    all_trades: list[TradeRecord] = []
    per_coin_metrics: dict[str, list[PerformanceMetrics]] = {"in_sample": [], "out_of_sample": []}
    next_trade_id = 1

    for coin in cfg.coins:
        df_1h, df_15m = data_by_coin[coin]
        if cfg.strategy_mode == "breakout_retest":
            aligned = prepare_breakout_retest_frame(df_1h, cfg)
        else:
            aligned = prepare_strategy_frame(df_1h, df_15m, cfg)

        # Restrict to the shared aligned calendar window [min_ms, max_ms]
        aligned = aligned[
            (aligned["open_time_ms"] >= min_ms) & (aligned["open_time_ms"] <= max_ms)
        ].reset_index(drop=True)

        split_idx = int((aligned["open_time_ms"] < split_ms).sum())

        in_trades = simulate_split(
            aligned, coin, "in_sample", 0, split_idx, cfg, starting_trade_id=next_trade_id
        )
        next_trade_id += len(in_trades)

        out_trades = simulate_split(
            aligned, coin, "out_of_sample", split_idx, len(aligned), cfg, starting_trade_id=next_trade_id
        )
        next_trade_id += len(out_trades)

        all_trades.extend(in_trades)
        all_trades.extend(out_trades)

        per_coin_metrics["in_sample"].append(
            compute_metrics(in_trades, coin, "in_sample", in_sample_days)
        )
        per_coin_metrics["out_of_sample"].append(
            compute_metrics(out_trades, coin, "out_of_sample", out_sample_days)
        )

    in_all = [t for t in all_trades if t.split == "in_sample"]
    out_all = [t for t in all_trades if t.split == "out_of_sample"]

    combined_label = f"COMBINED ({len(cfg.coins)} Coins)"
    combined_metrics = {
        "in_sample": compute_metrics(in_all, combined_label, "in_sample", in_sample_days),
        "out_of_sample": compute_metrics(out_all, combined_label, "out_of_sample", out_sample_days),
    }

    split_info = {
        "min_ms": min_ms,
        "split_ms": split_ms,
        "max_ms": max_ms,
        "in_sample_days": in_sample_days,
        "out_sample_days": out_sample_days,
    }
    return all_trades, per_coin_metrics, combined_metrics, split_info
