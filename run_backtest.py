"""CLI entrypoint to download/cache OHLCV data and run the reproducible backtest."""

from __future__ import annotations

import argparse
from pathlib import Path

from backtester.config import BacktestConfig
from backtester.data_loader import DataSummary, load_or_download_ohlcv
from backtester.engine import run_backtest_all_coins
from backtester.report import save_and_print_reports


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reproducible zero-lookahead crypto backtester")
    parser.add_argument("--refresh", action="store_true", help="Force re-download of OHLCV data")
    parser.add_argument("--days", type=int, default=185, help="History days to fetch (default: 185)")
    parser.add_argument(
        "--coins",
        nargs="+",
        default=list(BacktestConfig.coins),
        help="List of trading pairs (default: BTC/USDT SOL/USDT BNB/USDT LINK/USDT)",
    )
    parser.add_argument(
        "--strategy",
        choices=["pullback", "breakout_retest"],
        default=BacktestConfig.strategy_mode,
        help="Strategy mode: breakout_retest (default) or pullback",
    )
    parser.add_argument(
        "--in-sample-only",
        action="store_true",
        help="Evaluate strictly on In-Sample (60%%) without touching Out-of-Sample",
    )
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="Cache directory")
    parser.add_argument("--reports-dir", type=Path, default=Path("reports"), help="Reports output directory")
    parser.add_argument("--tp-r", type=float, default=BacktestConfig.tp_r, help="Take-profit R multiple (default: 1.85)")
    parser.add_argument(
        "--max-trades-per-day",
        type=int,
        default=BacktestConfig.max_trades_per_day,
        help="Max trades per coin per UTC calendar day (default: 2)",
    )
    parser.add_argument(
        "--cooldown-bars",
        type=int,
        default=BacktestConfig.cooldown_bars,
        help="Post-loss cooldown bars on 15m (default: 4)",
    )
    parser.add_argument(
        "--swing-lookback",
        type=int,
        default=BacktestConfig.swing_lookback,
        help="15m swing lookback bars (default: 20)",
    )
    parser.add_argument(
        "--min-risk-pct",
        type=float,
        default=BacktestConfig.min_risk_pct,
        help="Minimum stop distance as fraction of entry price (default: 0.0050)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = BacktestConfig(
        coins=tuple(args.coins),
        history_days=args.days,
        strategy_mode=args.strategy,
        data_dir=args.data_dir,
        reports_dir=args.reports_dir,
        tp_r=args.tp_r,
        max_trades_per_day=args.max_trades_per_day,
        cooldown_bars=args.cooldown_bars,
        swing_lookback=args.swing_lookback,
        min_risk_pct=args.min_risk_pct,
    )

    data_by_coin = {}
    data_summaries: list[DataSummary] = []

    for coin in cfg.coins:
        df_1h, sum_1h = load_or_download_ohlcv(
            coin, cfg.trend_tf, cfg.history_days, cfg.data_dir, refresh=args.refresh
        )
        df_15m, sum_15m = load_or_download_ohlcv(
            coin, cfg.exec_tf, cfg.history_days, cfg.data_dir, refresh=args.refresh
        )
        data_by_coin[coin] = (df_1h, df_15m)
        data_summaries.extend([sum_1h, sum_15m])

    if args.in_sample_only:
        from backtester.engine import compute_chronological_split_ms, compute_metrics, simulate_split
        from backtester.strategy import prepare_breakout_retest_frame, prepare_strategy_frame

        frames_15m = {coin: pair[1] for coin, pair in data_by_coin.items()}
        min_ms, split_ms, _ = compute_chronological_split_ms(frames_15m, cfg.train_ratio)
        in_days = (split_ms - min_ms) / (1000 * 60 * 60 * 24)
        in_trades = []
        per_coin = []
        next_id = 1
        for coin in cfg.coins:
            df_1h, df_15m = data_by_coin[coin]
            aligned = (
                prepare_breakout_retest_frame(df_1h, cfg)
                if cfg.strategy_mode == "breakout_retest"
                else prepare_strategy_frame(df_1h, df_15m, cfg)
            )
            aligned_is = aligned[
                (aligned["open_time_ms"] >= min_ms) & (aligned["open_time_ms"] < split_ms)
            ].reset_index(drop=True)
            t = simulate_split(aligned_is, coin, "in_sample", 0, len(aligned_is), cfg, starting_trade_id=next_id)
            next_id += len(t)
            in_trades.extend(t)
            per_coin.append(compute_metrics(t, coin, "in_sample", in_days))
        comb = compute_metrics(in_trades, f"COMBINED ({len(cfg.coins)} Coins)", "in_sample", in_days)
        print(f"# In-Sample Only ({cfg.strategy_mode}) | {in_days:.1f} days")
        for m in per_coin + [comb]:
            print(
                f"{m.label:18s} | Trades={m.total_trades:3d} | T/30d={m.trades_per_30d:5.2f} | "
                f"WR={m.win_rate_pct:5.2f}% | AvgWinNetR={m.avg_win_net_r:+.3f}R | "
                f"AvgFeeR=-{m.avg_fee_r:.3f}R | AvgNetR={m.avg_net_r:+.3f}R | "
                f"CumNetR={m.cum_net_r:+.2f}R | MaxDD={m.max_drawdown_r:.2f}R | MaxStreak={m.longest_losing_streak}"
            )
        return

    trades, per_coin_metrics, combined_metrics, split_info = run_backtest_all_coins(data_by_coin, cfg)
    save_and_print_reports(
        cfg, data_summaries, trades, per_coin_metrics, combined_metrics, split_info
    )


if __name__ == "__main__":
    main()
