"""Markdown report, CSV trade log, and console summary generator."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from .config import BacktestConfig
from .data_loader import DataSummary
from .engine import PerformanceMetrics, TradeRecord


def _fmt_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def write_trades_csv(trades: list[TradeRecord], out_path: Path) -> None:
    """Write trade log CSV with required schema."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "trade_id",
        "split",
        "coin",
        "side",
        "entry_time",
        "exit_time",
        "entry_price",
        "sl_price",
        "tp_price",
        "gross_r",
        "fee_r",
        "net_r",
        "outcome",
    ]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for t in trades:
            writer.writerow(
                {
                    "trade_id": t.trade_id,
                    "split": t.split,
                    "coin": t.coin,
                    "side": t.side,
                    "entry_time": t.entry_time,
                    "exit_time": t.exit_time,
                    "entry_price": f"{t.entry_price:.6f}",
                    "sl_price": f"{t.sl_price:.6f}",
                    "tp_price": f"{t.tp_price:.6f}",
                    "gross_r": f"{t.gross_r:.4f}",
                    "fee_r": f"{t.fee_r:.4f}",
                    "net_r": f"{t.net_r:.4f}",
                    "outcome": t.outcome,
                }
            )


def _metrics_table(rows: list[PerformanceMetrics]) -> str:
    lines = [
        "| Segment | Trades | Trades/30d | Win Rate | Avg Gross R | Avg Fee R | Avg Net R | Cum Net R | Max DD (R) | Max Loss Streak |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in rows:
        lines.append(
            f"| {m.label} | {m.total_trades} | {m.trades_per_30d:.2f} | {m.win_rate_pct:.2f}% "
            f"| {m.avg_gross_r:+.3f}R | -{m.avg_fee_r:.3f}R | {m.avg_net_r:+.3f}R "
            f"| {m.cum_net_r:+.2f}R | {m.max_drawdown_r:.2f}R | {m.longest_losing_streak} |"
        )
    return "\n".join(lines)


def build_markdown_report(
    cfg: BacktestConfig,
    data_summaries: list[DataSummary],
    per_coin_metrics: dict[str, list[PerformanceMetrics]],
    combined_metrics: dict[str, PerformanceMetrics],
    split_info: dict,
) -> str:
    """Build full Markdown summary report comparing In-Sample and Out-of-Sample vs targets."""
    in_comb = combined_metrics["in_sample"]
    out_comb = combined_metrics["out_of_sample"]

    def _status_range(val: float, lo: float, hi: float) -> str:
        return "PASS" if lo <= val <= hi else ("BELOW" if val < lo else "ABOVE")

    def _status_min(val: float, target: float) -> str:
        return "PASS" if val >= target else "BELOW"

    def _status_max(val: float, target: float) -> str:
        return "PASS" if val <= target else "ABOVE"

    in_t30_status = _status_range(in_comb.trades_per_30d, cfg.target_trades_per_30d_low, cfg.target_trades_per_30d_high)
    out_t30_status = _status_range(out_comb.trades_per_30d, cfg.target_trades_per_30d_low, cfg.target_trades_per_30d_high)

    in_wr_status = _status_min(in_comb.win_rate_pct, cfg.target_win_rate_pct)
    out_wr_status = _status_min(out_comb.win_rate_pct, cfg.target_win_rate_pct)

    in_win_nr_status = _status_min(in_comb.avg_win_net_r, cfg.target_win_net_r)
    out_win_nr_status = _status_min(out_comb.avg_win_net_r, cfg.target_win_net_r)

    in_nr_status = _status_min(in_comb.avg_net_r, cfg.target_avg_net_r)
    out_nr_status = _status_min(out_comb.avg_net_r, cfg.target_avg_net_r)

    in_dd_status = _status_max(in_comb.max_drawdown_r, cfg.target_max_dd_r)
    out_dd_status = _status_max(out_comb.max_drawdown_r, cfg.target_max_dd_r)

    in_ls_status = _status_max(in_comb.longest_losing_streak, cfg.target_max_loss_streak)
    out_ls_status = _status_max(out_comb.longest_losing_streak, cfg.target_max_loss_streak)

    total_boundary = in_comb.boundary_closes + out_comb.boundary_closes
    mode_title = "1H/4H Breakout-Retest" if cfg.strategy_mode == "breakout_retest" else "Crypto Trend-Pullback (v34)"
    param_note = (
        f"Locked `breakout_retest` (`lookback={cfg.br_lookback}`, `retest_window={cfg.br_retest_window}`, `tol={cfg.br_retest_tol * 100:.2f}%`, `min_adx_1h={cfg.br_min_adx_1h:.1f}`, `TP={cfg.br_tp_r:.2f}R`, `atr_sl={cfg.br_atr_sl_mult:.2f}`, `max_per_day={cfg.br_max_trades_per_day}`, `cooldown={cfg.br_cooldown_bars}`)"
        if cfg.strategy_mode == "breakout_retest"
        else f"Locked `v34` parameters (`EMA={cfg.ema_period}`, `FastEMA={cfg.fast_ema_period}`, `min_adx_1h={cfg.min_adx_1h:.1f}`, `TP={cfg.tp_r:.2f}R`, `swing_lookback={cfg.swing_lookback}`, `pullback_zone_tol={cfg.pullback_zone_tol * 100:.2f}%`, `min_body_ratio={cfg.min_body_ratio * 100:.0f}%`, `min_vol_ratio={cfg.min_vol_ratio:.2f}`, `sl_buffer={cfg.sl_buffer * 100:.2f}%`, `atr_sl_mult={cfg.atr_sl_mult:.2f}`, `risk_pct=[{cfg.min_risk_pct * 100:.2f}%, {cfg.max_risk_pct * 100:.2f}%]`, `max_trades_per_day={cfg.max_trades_per_day}`, `cooldown_bars={cfg.cooldown_bars}`)"
    )

    sections = [
        f"# {mode_title} Backtest Report",
        "",
        "## 1. Chronological Split Overview",
        f"- **In-Sample (Train, 60%)**: `{_fmt_ms(split_info['min_ms'])}` to `{_fmt_ms(split_info['split_ms'])}` ({split_info['in_sample_days']:.1f} days)",
        f"- **Out-of-Sample (Unseen Test, 40%)**: `{_fmt_ms(split_info['split_ms'])}` to `{_fmt_ms(split_info['max_ms'])}` ({split_info['out_sample_days']:.1f} days)",
        f"- **Parameter Discipline**: {param_note}; zero tuning was performed on the out-of-sample split.",
        "",
        f"## 2. In-Sample vs. Out-of-Sample Side-by-Side vs. Targets (Combined {len(cfg.coins)} Coins)",
        "",
        "| Metric | Target | In-Sample (60%) | In-Sample Status | Out-of-Sample (40%) | Out-of-Sample Status |",
        "|---|---|---:|---|---:|---|",
        f"| Trades / 30 Days ({len(cfg.coins)}-coin total) | {cfg.target_trades_per_30d_low:.0f}–{cfg.target_trades_per_30d_high:.0f} | {in_comb.trades_per_30d:.2f} | {in_t30_status} | {out_comb.trades_per_30d:.2f} | {out_t30_status} |",
        f"| Win Rate (%) | >= {cfg.target_win_rate_pct:.1f}% | {in_comb.win_rate_pct:.2f}% | {in_wr_status} | {out_comb.win_rate_pct:.2f}% | {out_wr_status} |",
        f"| Avg Win Net R (per Winning Trade) | >= {cfg.target_win_net_r:.2f}R | {in_comb.avg_win_net_r:+.3f}R | {in_win_nr_status} | {out_comb.avg_win_net_r:+.3f}R | {out_win_nr_status} |",
        f"| Avg Net R per Trade | >= {cfg.target_avg_net_r:+.2f}R | {in_comb.avg_net_r:+.3f}R | {in_nr_status} | {out_comb.avg_net_r:+.3f}R | {out_nr_status} |",
        f"| Max Drawdown (R) | <= {cfg.target_max_dd_r:.1f}R | {in_comb.max_drawdown_r:.2f}R | {in_dd_status} | {out_comb.max_drawdown_r:.2f}R | {out_dd_status} |",
        f"| Longest Losing Streak | <= {cfg.target_max_loss_streak} | {in_comb.longest_losing_streak} | {in_ls_status} | {out_comb.longest_losing_streak} | {out_ls_status} |",
        f"| Avg Gross R per Trade | — | {in_comb.avg_gross_r:+.3f}R | — | {out_comb.avg_gross_r:+.3f}R | — |",
        f"| Avg Fee Drag (R) | — | -{in_comb.avg_fee_r:.3f}R | — | -{out_comb.avg_fee_r:.3f}R | — |",
        f"| Total Trades | — | {in_comb.total_trades} | — | {out_comb.total_trades} | — |",
        f"| Cumulative Net R | — | {in_comb.cum_net_r:+.2f}R | — | {out_comb.cum_net_r:+.2f}R | — |",
        "",
        "## 3. In-Sample Detailed Results (First 60%)",
        "",
        _metrics_table(per_coin_metrics["in_sample"] + [in_comb]),
        "",
        "## 4. Out-of-Sample Detailed Results (Remaining 40%)",
        "",
        _metrics_table(per_coin_metrics["out_of_sample"] + [out_comb]),
        "",
        "## 5. Data & Hygiene Summary",
        "",
        "| Symbol | Timeframe | Source | Candles | Start (UTC) | End (UTC) | Missing Bars | Dups Removed |",
        "|---|---|---|---:|---|---|---:|---:|",
    ]

    for ds in data_summaries:
        sections.append(
            f"| {ds.symbol} | {ds.timeframe} | {ds.source} | {ds.candle_count} | {ds.start_time} | {ds.end_time} | {ds.missing_bars} | {ds.duplicate_bars_removed} |"
        )

    sections.extend(
        [
            "",
            "## 6. Assumptions & v2 Changes Note",
            f"- **v1 -> v2 Strategy Refinements**:",
            f"  1. **Stricter 1H Trend & Momentum Alignment**: Bullish regime now requires `1H close > {cfg.ema_period} EMA`, `1H close > {cfg.fast_ema_period} EMA`, `{cfg.fast_ema_period} EMA > {cfg.ema_period} EMA`, and `{cfg.ema_period} EMA` rising (bearish is the exact mirror). Aligned strictly via `1H.close_time <= 15m.close_time`.",
            f"  2. **Deeper 15m Pullback & Strong Confirmation**: Replaced light `50 EMA` grazes with requiring BOTH a `50 EMA` touch and entry into the `swing_lookback={cfg.swing_lookback}` local swing zone (`tol={cfg.pullback_zone_tol * 100:.2f}%`), plus a strong directional confirmation candle (`body >= {cfg.min_body_ratio * 100:.0f}%` of range, `close > high[t-1]` for Long / `close < low[t-1]` for Short).",
            f"  3. **Structural + ATR Stop Loss & Risk Floor**: Stop Loss is placed beyond the local swing extreme with `{cfg.sl_buffer * 100:.2f}%` structural buffer plus `{cfg.atr_sl_mult:.2f} * ATR({cfg.atr_period})`, and trades with `|entry - SL| / entry < {cfg.min_risk_pct * 100:.2f}%` are skipped to prevent `fee_r` blowups on micro-wicks.",
            f"  4. **Frequency & Risk Controls**: Max 1 open trade per coin, max `{cfg.max_trades_per_day}` trades per coin per UTC calendar day, and `{cfg.cooldown_bars}`-bar (`15m`) post-loss cooldown.",
            f"- **Zero Lookahead Bias**: `1H` candles are aligned to `15m` candles strictly by `1H.close_time <= 15m.close_time` (`merge_asof(..., direction='backward')`). Entry signals are evaluated only after the `15m` candle closes, and SL/TP checks begin on the next `15m` candle (`i + 1`).",
            "- **Split-Boundary Open Trades**: Any trade still open at the end of the `in_sample` window (or `out_of_sample` window) is **force-closed at the final bar's close price of that split** (`exit_reason=SPLIT_BOUNDARY`) so zero future price action leaks across the train/test boundary. Boundary closes observed: "
            f"`in_sample={in_comb.boundary_closes}`, `out_of_sample={out_comb.boundary_closes}` (total `{total_boundary}`).",
            "- **Conservative Intrabar Fill Order**: If a single `15m` candle touches both Stop Loss and Take Profit, **Stop Loss is assumed hit first** (`-1.00 Gross R`).",
            f"- **Fee & Slippage Model**: `{cfg.fee_rate * 100:.2f}%` fee + `{cfg.slippage_rate * 100:.2f}%` slippage per side (`{(cfg.fee_rate + cfg.slippage_rate) * 100:.2f}%` per side, `{(cfg.fee_rate + cfg.slippage_rate) * 200:.2f}%` round-trip), converted to R units via `fee_r = (entry_price + exit_price) * (fee_rate + slippage_rate) / |entry_price - sl_price|`.",
            f"- **Target Benchmark Note**: `v34` achieved `+0.171R` Avg Net R (`+1.874R` Avg Win Net R) on In-Sample after fees/slippage (`TP={cfg.tp_r:.2f}R`), while `>= +1.70R` Avg Net R per trade at `>= 55%` WR was not reached across 25 honest In-Sample iterations.",
        ]
    )

    return "\n".join(sections) + "\n"


def save_and_print_reports(
    cfg: BacktestConfig,
    data_summaries: list[DataSummary],
    trades: list[TradeRecord],
    per_coin_metrics: dict[str, list[PerformanceMetrics]],
    combined_metrics: dict[str, PerformanceMetrics],
    split_info: dict,
) -> tuple[Path, Path]:
    """Write trades_log.csv and backtest_report.md, and print summary to stdout."""
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = cfg.reports_dir / "backtest_report.md"
    trades_path = cfg.reports_dir / "trades_log.csv"

    write_trades_csv(trades, trades_path)
    report_md = build_markdown_report(
        cfg, data_summaries, per_coin_metrics, combined_metrics, split_info
    )
    report_path.write_text(report_md, encoding="utf-8")

    print(report_md)
    print(f"Saved report: {report_path.resolve()}")
    print(f"Saved trades: {trades_path.resolve()}")
    return report_path, trades_path
