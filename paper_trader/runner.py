"""Closed-bar live paper-trading evaluator across all 3 breakout-retest models."""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from backtester.data_loader import (
    BINANCE_ENDPOINTS,
    TF_MS,
    _fetch_binance,
    _fetch_bybit,
    _fetch_okx,
    normalize_ohlcv_df,
)
from backtester.engine import check_intrabar_exit, compute_fee_r
from backtester.strategy import compute_rsi, evaluate_breakout_retest_at_bar, prepare_breakout_retest_frame

from .env import PaperTraderSettings
from .models import COINS_6, ModelSpec
from .storage import PaperStorage
from .telegram_client import TelegramAlerter


def fetch_recent_1h_ohlcv(symbol: str, lookback_hours: int, now_ms: int | None = None) -> pd.DataFrame:
    """Fetch strictly completed 1H candles from public endpoints with fallback."""
    cur_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    step_ms = TF_MS["1h"]
    # Latest completed candle open_time is at most floor(cur_ms/1h)*1h - 1h
    end_open_ms = (cur_ms // step_ms) * step_ms - step_ms
    start_ms = end_open_ms - lookback_hours * step_ms

    sources = [
        ("binance_vision", lambda: _fetch_binance(BINANCE_ENDPOINTS[0], symbol, "1h", start_ms, end_open_ms)),
        ("binance_spot", lambda: _fetch_binance(BINANCE_ENDPOINTS[1], symbol, "1h", start_ms, end_open_ms)),
        ("bybit_spot", lambda: _fetch_bybit(symbol, "1h", start_ms, end_open_ms)),
        ("okx_spot", lambda: _fetch_okx(symbol, "1h", start_ms, end_open_ms)),
    ]
    errors: list[str] = []
    rows: list[list] = []
    for name, fn in sources:
        try:
            res = fn()
            if res:
                rows = res
                break
            errors.append(f"{name}: 0 candles")
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    if not rows:
        raise RuntimeError(f"Failed to fetch recent 1H OHLCV for {symbol}: {'; '.join(errors)}")

    raw_df = pd.DataFrame(rows, columns=["open_time_ms", "open", "high", "low", "close", "volume"])
    df, _, _ = normalize_ohlcv_df(raw_df, "1h")
    # Strict closed-bar filter: open_time_ms + 1h <= cur_ms
    df = df[df["open_time_ms"] + step_ms <= cur_ms].reset_index(drop=True)
    return df


def fetch_spot_mark_price(symbol: str) -> float | None:
    """Fetch latest spot price purely for live unrealized R display (never used for signals/exits)."""
    pair = symbol.replace("/", "").upper()
    for base in ("https://data-api.binance.vision/api/v3/ticker/price", "https://api.binance.com/api/v3/ticker/price"):
        try:
            req = urllib.request.Request(f"{base}?symbol={pair}", headers={"User-Agent": "AntigravityPaperTrader/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return float(data["price"])
        except Exception:
            continue
    return None


def fetch_spot_mark_prices_batch(coins: tuple[str, ...] = COINS_6) -> dict[str, float]:
    """Fetch latest spot mark prices for all coins in one fast call (display-only, never for strategy)."""
    pair_to_coin = {c.replace("/", "").upper(): c for c in coins}
    symbols_param = urllib.parse.quote(json.dumps(list(pair_to_coin.keys()), separators=(",", ":")))
    for base in ("https://data-api.binance.vision/api/v3/ticker/price", "https://api.binance.com/api/v3/ticker/price"):
        try:
            req = urllib.request.Request(
                f"{base}?symbols={symbols_param}",
                headers={"User-Agent": "AntigravityPaperTrader/1.0"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
                out: dict[str, float] = {}
                for row in rows:
                    coin = pair_to_coin.get(str(row.get("symbol", "")).upper())
                    if coin and row.get("price") is not None:
                        out[coin] = float(row["price"])
                if out:
                    return out
        except Exception:
            continue

    fallback: dict[str, float] = {}
    for coin in coins:
        price = fetch_spot_mark_price(coin)
        if price is not None:
            fallback[coin] = price
    return fallback


def refresh_live_display_prices(storage: PaperStorage, coins: tuple[str, ...] = COINS_6) -> dict[str, float]:
    """Display-only 5s price refresh: updates UI mark prices and unrealized R without touching strategy state."""
    prices = fetch_spot_mark_prices_batch(coins)
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if prices:
        for coin, price in prices.items():
            storage.update_coin_display_price(coin, price)
            storage.update_open_display_marks(coin, price)
        storage.set_meta("live_price_poll_utc", now_utc)
        storage.set_meta("live_price_error", "")
    else:
        storage.set_meta("live_price_error", "Live ticker price fetch returned 0 prices")
    return prices


def evaluate_coin_bars_for_model(
    df_1h: pd.DataFrame,
    spec: ModelSpec,
    coin: str,
    storage: PaperStorage,
    settings: PaperTraderSettings,
    alerter: TelegramAlerter,
    mark_price: float | None = None,
    seed_bars: int = 0,
    send_alerts: bool = True,
) -> dict[str, int]:
    """
    Evaluate strictly newly closed 1H bars for (model, coin) with zero lookahead.
    Returns counts dict: {'opened': int, 'closed': int}.
    """
    aligned = prepare_breakout_retest_frame(df_1h, spec.config)
    if aligned.empty:
        return {"opened": 0, "closed": 0}

    last_processed_ms, last_loss_ms, daily_counts = storage.get_model_state(spec.key, coin)
    latest_closed_ms = int(aligned["open_time_ms"].iloc[-1])

    # First-ever initialization: start strictly forward-live from latest closed bar unless seed_bars > 0
    if last_processed_ms == 0:
        if seed_bars > 0 and len(aligned) > seed_bars:
            last_processed_ms = int(aligned["open_time_ms"].iloc[-seed_bars - 1])
        else:
            storage.save_model_state(spec.key, coin, latest_closed_ms, None, {})
            return {"opened": 0, "closed": 0}

    if latest_closed_ms <= last_processed_ms:
        if mark_price is not None:
            storage.update_open_mark(spec.key, coin, mark_price)
        return {"opened": 0, "closed": 0}

    opened_cnt = 0
    closed_cnt = 0
    cfg = spec.config
    step_ms = TF_MS["1h"]

    for i in range(len(aligned)):
        ts_ms = int(aligned["open_time_ms"].iat[i])
        if ts_ms <= last_processed_ms:
            continue

        bar_time_utc = aligned["timestamp"].iat[i].strftime("%Y-%m-%dT%H:%M:%SZ")
        high_i = float(aligned["high"].iat[i])
        low_i = float(aligned["low"].iat[i])
        close_i = float(aligned["close"].iat[i])

        active = storage.get_open_trade(spec.key, coin)
        if active is not None:
            exit_res = check_intrabar_exit(
                active["side"],
                high_i,
                low_i,
                float(active["current_sl"]),
                float(active["tp_price"]),
                cfg.br_tp_r,
            )
            if exit_res is not None:
                exit_price, _, reason = exit_res
                gross_r = (
                    (exit_price - float(active["entry_price"])) / float(active["risk_quote"])
                    if active["side"] == "LONG"
                    else (float(active["entry_price"]) - exit_price) / float(active["risk_quote"])
                )
                fee_r = compute_fee_r(
                    float(active["entry_price"]),
                    exit_price,
                    float(active["risk_quote"]),
                    cfg.fee_rate,
                    cfg.slippage_rate,
                )
                net_r = gross_r - fee_r
                pnl_usd = net_r * float(active["risk_usd"])
                outcome = "W" if net_r > 0 else "L"

                storage.close_trade(
                    active["trade_uid"],
                    bar_time_utc,
                    ts_ms,
                    exit_price,
                    gross_r,
                    fee_r,
                    net_r,
                    pnl_usd,
                    outcome,
                    reason,
                )
                closed_cnt += 1
                if outcome == "L":
                    last_loss_ms = ts_ms

                closed_row = {
                    **active,
                    "exit_time": bar_time_utc,
                    "exit_price": exit_price,
                    "gross_r": gross_r,
                    "fee_r": fee_r,
                    "net_r": net_r,
                    "pnl_usd": pnl_usd,
                    "outcome": outcome,
                    "exit_reason": reason,
                }
                storage.log_event(
                    "INFO",
                    spec.key,
                    f"Closed {active['trade_uid']} ({outcome}, {reason}) net_r={net_r:+.3f}R pnl=${pnl_usd:+.2f}",
                )
                if send_alerts and not active["telegram_close_sent"]:
                    ok, detail = alerter.send_trade_close(closed_row)
                    if ok:
                        storage.mark_telegram_close_sent(active["trade_uid"])
                    elif alerter.is_configured and alerter.alert_on_close:
                        storage.log_event("WARN", spec.key, f"Telegram close alert failed for {active['trade_uid']}: {detail}")

                last_processed_ms = ts_ms
                storage.save_model_state(spec.key, coin, last_processed_ms, last_loss_ms, daily_counts)
                continue

            # Update Chandelier trailing stop strictly AFTER bar i closes (for bar i+1 onward)
            raw_atr = aligned["atr_1h"].iat[i] if "atr_1h" in aligned.columns else None
            cur_sl = float(active["current_sl"])
            peak_p = float(active["peak_price"])
            trail_act = int(active["trail_active"])
            if cfg.br_trail_atr_mult > 0 and raw_atr is not None and pd.notna(raw_atr):
                atr_i = float(raw_atr)
                if active["side"] == "LONG":
                    peak_p = max(peak_p, high_i)
                    if (peak_p - float(active["entry_price"])) / float(active["risk_quote"]) >= cfg.br_trail_activate_r:
                        trail_act = 1
                        new_sl = peak_p - cfg.br_trail_atr_mult * atr_i
                        if new_sl > cur_sl:
                            cur_sl = new_sl

            live_p = mark_price if mark_price is not None else close_i
            unr = (live_p - float(active["entry_price"])) / float(active["risk_quote"])
            storage.update_open_trade_trail(active["trade_uid"], cur_sl, peak_p, trail_act, live_p, unr)
            last_processed_ms = ts_ms
            storage.save_model_state(spec.key, coin, last_processed_ms, last_loss_ms, daily_counts)
            continue

        # Cooldown check (bars elapsed since last loss)
        if last_loss_ms is not None and ((ts_ms - last_loss_ms) // step_ms) <= cfg.br_cooldown_bars:
            last_processed_ms = ts_ms
            storage.save_model_state(spec.key, coin, last_processed_ms, last_loss_ms, daily_counts)
            continue

        # Daily cap per coin per UTC day
        entry_day = aligned["timestamp"].iat[i].strftime("%Y-%m-%d")
        if cfg.br_max_trades_per_day > 0 and daily_counts.get(entry_day, 0) >= cfg.br_max_trades_per_day:
            last_processed_ms = ts_ms
            storage.save_model_state(spec.key, coin, last_processed_ms, last_loss_ms, daily_counts)
            continue

        sig = evaluate_breakout_retest_at_bar(aligned, i, cfg)
        if sig is not None:
            trade_uid = f"{spec.key}-{coin.replace('/', '')}-{ts_ms}"
            risk_usd = settings.initial_capital_usd * settings.base_risk_pct * spec.risk_weight
            risk_pct = sig.risk_quote / sig.entry_price
            notional_usd = risk_usd / risk_pct if risk_pct > 0 else 0.0
            live_p = mark_price if mark_price is not None else sig.entry_price
            unr = (live_p - sig.entry_price) / sig.risk_quote

            trade_row = {
                "trade_uid": trade_uid,
                "model_key": spec.key,
                "model_name": spec.display_name,
                "coin": coin,
                "side": sig.side,
                "entry_time": bar_time_utc,
                "entry_ts_ms": ts_ms,
                "entry_price": sig.entry_price,
                "initial_sl": sig.sl_price,
                "current_sl": sig.sl_price,
                "tp_price": sig.tp_price,
                "peak_price": sig.entry_price,
                "trail_rule": spec.trail_rule_desc,
                "risk_quote": sig.risk_quote,
                "risk_weight": spec.risk_weight,
                "risk_usd": risk_usd,
                "notional_usd": notional_usd,
                "mark_price": live_p,
                "unrealized_r": unr,
            }
            inserted = storage.insert_open_trade(trade_row)
            if inserted:
                opened_cnt += 1
                daily_counts[entry_day] = daily_counts.get(entry_day, 0) + 1
                storage.log_event(
                    "INFO",
                    spec.key,
                    f"Opened {trade_uid} @ {sig.entry_price:.4f} SL={sig.sl_price:.4f} TP={sig.tp_price:.4f}",
                )
                if send_alerts:
                    ok, detail = alerter.send_trade_open(trade_row)
                    if ok:
                        storage.mark_telegram_open_sent(trade_uid)
                    elif alerter.is_configured:
                        storage.log_event("WARN", spec.key, f"Telegram open alert failed for {trade_uid}: {detail}")

        last_processed_ms = ts_ms
        storage.save_model_state(spec.key, coin, last_processed_ms, last_loss_ms, daily_counts)

    return {"opened": opened_cnt, "closed": closed_cnt}


def run_poll_cycle(
    specs: list[ModelSpec],
    storage: PaperStorage,
    settings: PaperTraderSettings,
    alerter: TelegramAlerter,
    seed_bars: int = 0,
    send_alerts: bool = True,
) -> dict[str, int]:
    """Execute one full 6-coin, 3-model closed-bar evaluation cycle."""
    totals = {"opened": 0, "closed": 0, "errors": 0}
    for coin in COINS_6:
        try:
            df_1h = fetch_recent_1h_ohlcv(coin, settings.lookback_hours)
            mark_price = fetch_spot_mark_price(coin)
            if not df_1h.empty:
                ordered_1h = df_1h.sort_values("open_time_ms").reset_index(drop=True)
                last_row = ordered_1h.iloc[-1]
                last_bar_ts_ms = int(last_row["open_time_ms"])
                last_bar_time = last_row["timestamp"].strftime("%Y-%m-%dT%H:%M:%SZ")
                rsi_period = specs[0].config.rsi_period if specs else 14
                rsi_series = compute_rsi(ordered_1h["close"], rsi_period)
                last_rsi = rsi_series.iloc[-1]
                rsi_1h = round(float(last_rsi), 2) if pd.notna(last_rsi) else None
                snapshot_price = float(mark_price) if mark_price is not None else float(last_row["close"])
                storage.upsert_coin_snapshot(
                    coin=coin,
                    mark_price=snapshot_price,
                    last_bar_time=last_bar_time,
                    last_bar_ts_ms=last_bar_ts_ms,
                    rsi_1h=rsi_1h,
                )
        except Exception as exc:
            totals["errors"] += 1
            msg = f"Data fetch failed for {coin}: {exc}"
            storage.log_event("ERROR", "system", msg)
            storage.set_meta("last_error", msg)
            continue

        for spec in specs:
            try:
                res = evaluate_coin_bars_for_model(
                    df_1h=df_1h,
                    spec=spec,
                    coin=coin,
                    storage=storage,
                    settings=settings,
                    alerter=alerter,
                    mark_price=mark_price,
                    seed_bars=seed_bars,
                    send_alerts=send_alerts,
                )
                totals["opened"] += res["opened"]
                totals["closed"] += res["closed"]
            except Exception as exc:
                totals["errors"] += 1
                msg = f"Evaluation failed for {spec.key}/{coin}: {exc}"
                storage.log_event("ERROR", spec.key, msg)
                storage.set_meta("last_error", msg)

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    storage.set_meta("last_poll_utc", now_utc)
    if totals["errors"] == 0:
        storage.set_meta("last_error", "")
    return totals
