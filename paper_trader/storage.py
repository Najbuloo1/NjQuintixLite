"""Thread-safe SQLite persistence and portfolio/per-model/per-coin analytics."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .models import COINS_6, ModelSpec


class PaperStorage:
    """SQLite state store for 3-model paper trading."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_uid TEXT UNIQUE NOT NULL,
                    model_key TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    coin TEXT NOT NULL,
                    side TEXT NOT NULL,
                    status TEXT NOT NULL,
                    entry_time TEXT NOT NULL,
                    entry_ts_ms INTEGER NOT NULL,
                    exit_time TEXT,
                    exit_ts_ms INTEGER,
                    entry_price REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    current_sl REAL NOT NULL,
                    tp_price REAL NOT NULL,
                    peak_price REAL NOT NULL,
                    trail_active INTEGER NOT NULL DEFAULT 0,
                    trail_rule TEXT NOT NULL,
                    risk_quote REAL NOT NULL,
                    risk_weight REAL NOT NULL,
                    risk_usd REAL NOT NULL,
                    notional_usd REAL NOT NULL,
                    mark_price REAL NOT NULL,
                    unrealized_r REAL NOT NULL DEFAULT 0.0,
                    exit_price REAL,
                    gross_r REAL,
                    fee_r REAL,
                    net_r REAL,
                    pnl_usd REAL,
                    outcome TEXT,
                    exit_reason TEXT,
                    telegram_open_sent INTEGER NOT NULL DEFAULT 0,
                    telegram_close_sent INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS model_state (
                    model_key TEXT NOT NULL,
                    coin TEXT NOT NULL,
                    last_processed_ts_ms INTEGER NOT NULL DEFAULT 0,
                    last_loss_ts_ms INTEGER,
                    daily_counts_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (model_key, coin)
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    level TEXT NOT NULL,
                    model_key TEXT NOT NULL,
                    message TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runtime_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS coin_snapshots (
                    coin TEXT PRIMARY KEY,
                    mark_price REAL,
                    prev_mark_price REAL,
                    last_bar_time TEXT NOT NULL DEFAULT '',
                    last_bar_ts_ms INTEGER NOT NULL DEFAULT 0,
                    rsi_1h REAL,
                    updated_at_utc TEXT NOT NULL DEFAULT ''
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(coin_snapshots)").fetchall()}
            if "prev_mark_price" not in cols:
                conn.execute("ALTER TABLE coin_snapshots ADD COLUMN prev_mark_price REAL")

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO runtime_meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, value),
            )

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT v FROM runtime_meta WHERE k=?", (key,)).fetchone()
            return row["v"] if row else default

    def log_event(self, level: str, model_key: str, message: str) -> None:
        ts_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO events(ts_utc, level, model_key, message) VALUES(?, ?, ?, ?)",
                (ts_utc, level, model_key, message),
            )

    def get_model_state(self, model_key: str, coin: str) -> tuple[int, int | None, dict[str, int]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT last_processed_ts_ms, last_loss_ts_ms, daily_counts_json FROM model_state WHERE model_key=? AND coin=?",
                (model_key, coin),
            ).fetchone()
            if not row:
                return 0, None, {}
            return (
                int(row["last_processed_ts_ms"]),
                int(row["last_loss_ts_ms"]) if row["last_loss_ts_ms"] is not None else None,
                json.loads(row["daily_counts_json"] or "{}"),
            )

    def save_model_state(
        self, model_key: str, coin: str, last_processed_ts_ms: int, last_loss_ts_ms: int | None, daily_counts: dict[str, int]
    ) -> None:
        # Keep only the most recent 14 days in daily_counts_json
        trimmed = dict(sorted(daily_counts.items())[-14:])
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO model_state(model_key, coin, last_processed_ts_ms, last_loss_ts_ms, daily_counts_json)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(model_key, coin) DO UPDATE SET
                    last_processed_ts_ms=excluded.last_processed_ts_ms,
                    last_loss_ts_ms=excluded.last_loss_ts_ms,
                    daily_counts_json=excluded.daily_counts_json
                """,
                (model_key, coin, last_processed_ts_ms, last_loss_ts_ms, json.dumps(trimmed)),
            )

    def get_open_trade(self, model_key: str, coin: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM trades WHERE model_key=? AND coin=? AND status='OPEN' ORDER BY id DESC LIMIT 1",
                (model_key, coin),
            ).fetchone()
            return dict(row) if row else None

    def insert_open_trade(self, trade: dict[str, Any]) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO trades(
                    trade_uid, model_key, model_name, coin, side, status,
                    entry_time, entry_ts_ms, entry_price, initial_sl, current_sl,
                    tp_price, peak_price, trail_active, trail_rule, risk_quote,
                    risk_weight, risk_usd, notional_usd, mark_price, unrealized_r
                ) VALUES(?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, 0.0)
                """,
                (
                    trade["trade_uid"],
                    trade["model_key"],
                    trade["model_name"],
                    trade["coin"],
                    trade["side"],
                    trade["entry_time"],
                    trade["entry_ts_ms"],
                    trade["entry_price"],
                    trade["initial_sl"],
                    trade["current_sl"],
                    trade["tp_price"],
                    trade["peak_price"],
                    trade["trail_rule"],
                    trade["risk_quote"],
                    trade["risk_weight"],
                    trade["risk_usd"],
                    trade["notional_usd"],
                    trade["entry_price"],
                ),
            )
            return cur.rowcount > 0

    def update_open_trade_trail(
        self, trade_uid: str, current_sl: float, peak_price: float, trail_active: int, mark_price: float, unrealized_r: float
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE trades
                SET current_sl=?, peak_price=?, trail_active=?, mark_price=?, unrealized_r=?
                WHERE trade_uid=? AND status='OPEN'
                """,
                (current_sl, peak_price, trail_active, mark_price, unrealized_r, trade_uid),
            )

    def update_open_mark(self, model_key: str, coin: str, mark_price: float) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT trade_uid, side, entry_price, risk_quote FROM trades WHERE model_key=? AND coin=? AND status='OPEN'",
                (model_key, coin),
            ).fetchone()
            if not row:
                return
            unr = (
                (mark_price - row["entry_price"]) / row["risk_quote"]
                if row["side"] == "LONG"
                else (row["entry_price"] - mark_price) / row["risk_quote"]
            )
            conn.execute(
                "UPDATE trades SET mark_price=?, unrealized_r=? WHERE trade_uid=?",
                (mark_price, unr, row["trade_uid"]),
            )

    def update_open_display_marks(self, coin: str, mark_price: float) -> None:
        """Display-only: refresh mark_price and unrealized_r on OPEN trades without altering SL/trail/state."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT trade_uid, side, entry_price, risk_quote FROM trades WHERE coin=? AND status='OPEN'",
                (coin,),
            ).fetchall()
            for row in rows:
                rq = float(row["risk_quote"])
                if rq <= 0:
                    continue
                unr = (
                    (mark_price - float(row["entry_price"])) / rq
                    if row["side"] == "LONG"
                    else (float(row["entry_price"]) - mark_price) / rq
                )
                conn.execute(
                    "UPDATE trades SET mark_price=?, unrealized_r=? WHERE trade_uid=? AND status='OPEN'",
                    (mark_price, unr, row["trade_uid"]),
                )

    def close_trade(
        self,
        trade_uid: str,
        exit_time: str,
        exit_ts_ms: int,
        exit_price: float,
        gross_r: float,
        fee_r: float,
        net_r: float,
        pnl_usd: float,
        outcome: str,
        exit_reason: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE trades
                SET status='CLOSED', exit_time=?, exit_ts_ms=?, exit_price=?,
                    gross_r=?, fee_r=?, net_r=?, pnl_usd=?, outcome=?, exit_reason=?,
                    mark_price=?, unrealized_r=0.0
                WHERE trade_uid=? AND status='OPEN'
                """,
                (
                    exit_time,
                    exit_ts_ms,
                    exit_price,
                    gross_r,
                    fee_r,
                    net_r,
                    pnl_usd,
                    outcome,
                    exit_reason,
                    exit_price,
                    trade_uid,
                ),
            )

    def mark_telegram_open_sent(self, trade_uid: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE trades SET telegram_open_sent=1 WHERE trade_uid=?", (trade_uid,))

    def mark_telegram_close_sent(self, trade_uid: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE trades SET telegram_close_sent=1 WHERE trade_uid=?", (trade_uid,))

    def list_trades(
        self, model_key: str = "ALL", coin: str = "ALL", status: str = "ALL", limit: int = 500
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if model_key != "ALL":
            clauses.append("model_key=?")
            params.append(model_key)
        if coin != "ALL":
            clauses.append("coin=?")
            params.append(coin)
        if status != "ALL":
            clauses.append("status=?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM trades {where} ORDER BY entry_ts_ms DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock, self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_events(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            ]

    def upsert_coin_snapshot(
        self,
        coin: str,
        mark_price: float | None,
        last_bar_time: str,
        last_bar_ts_ms: int,
        rsi_1h: float | None,
    ) -> None:
        """Persist latest polled mark price, last closed bar timestamp, and RSI_1H per coin."""
        updated_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT mark_price, prev_mark_price FROM coin_snapshots WHERE coin=?", (coin,)).fetchone()
            prev_p = existing["prev_mark_price"] if existing else mark_price
            if existing and existing["mark_price"] is not None and mark_price is not None:
                if abs(float(existing["mark_price"]) - float(mark_price)) > 1e-12:
                    prev_p = float(existing["mark_price"])
            conn.execute(
                """
                INSERT INTO coin_snapshots(coin, mark_price, prev_mark_price, last_bar_time, last_bar_ts_ms, rsi_1h, updated_at_utc)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(coin) DO UPDATE SET
                    mark_price=excluded.mark_price,
                    prev_mark_price=excluded.prev_mark_price,
                    last_bar_time=excluded.last_bar_time,
                    last_bar_ts_ms=excluded.last_bar_ts_ms,
                    rsi_1h=excluded.rsi_1h,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (coin, mark_price, prev_p, last_bar_time, last_bar_ts_ms, rsi_1h, updated_at_utc),
            )

    def update_coin_display_price(self, coin: str, mark_price: float) -> None:
        """Display-only 5s ticker update: update mark_price/prev_mark_price without altering 1H bar/RSI fields."""
        updated_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT mark_price, prev_mark_price FROM coin_snapshots WHERE coin=?", (coin,)).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO coin_snapshots(coin, mark_price, prev_mark_price, last_bar_time, last_bar_ts_ms, rsi_1h, updated_at_utc)
                    VALUES(?, ?, ?, '', 0, NULL, ?)
                    """,
                    (coin, mark_price, mark_price, updated_at_utc),
                )
            else:
                prev_p = existing["prev_mark_price"]
                if existing["mark_price"] is not None and abs(float(existing["mark_price"]) - float(mark_price)) > 1e-12:
                    prev_p = float(existing["mark_price"])
                conn.execute(
                    """
                    UPDATE coin_snapshots
                    SET mark_price=?, prev_mark_price=?, updated_at_utc=?
                    WHERE coin=?
                    """,
                    (mark_price, prev_p, updated_at_utc, coin),
                )

    def get_coin_snapshots(self) -> dict[str, dict[str, Any]]:
        """Return latest polled market snapshots keyed by coin symbol."""
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM coin_snapshots").fetchall()
            return {row["coin"]: dict(row) for row in rows}

    def _calc_group_stats(self, closed_rows: list[dict[str, Any]], open_count: int, active_days: float) -> dict[str, Any]:
        ordered = sorted(closed_rows, key=lambda r: (r["exit_ts_ms"] or 0, r["entry_ts_ms"], r["id"]))
        total = len(ordered)
        if total == 0:
            return {
                "trades": 0,
                "open_trades": open_count,
                "wins": 0,
                "losses": 0,
                "win_rate_pct": 0.0,
                "trades_per_30d": 0.0,
                "avg_gross_r": 0.0,
                "avg_fee_r": 0.0,
                "avg_net_r": 0.0,
                "cum_net_r": 0.0,
                "weighted_net_r": 0.0,
                "cum_pnl_usd": 0.0,
                "max_drawdown_r": 0.0,
                "longest_losing_streak": 0,
            }

        wins = sum(1 for r in ordered if r["outcome"] == "W")
        losses = total - wins
        avg_gross_r = sum(float(r["gross_r"]) for r in ordered) / total
        avg_fee_r = sum(float(r["fee_r"]) for r in ordered) / total
        avg_net_r = sum(float(r["net_r"]) for r in ordered) / total
        cum_net_r = sum(float(r["net_r"]) for r in ordered)
        weighted_net_r = sum(float(r["net_r"]) * float(r["risk_weight"]) for r in ordered)
        cum_pnl_usd = sum(float(r["pnl_usd"]) for r in ordered)
        trades_per_30d = (total / active_days) * 30.0 if active_days > 0 else 0.0

        eq = 0.0
        peak = 0.0
        max_dd = 0.0
        cur_streak = 0
        max_streak = 0
        for r in ordered:
            eq += float(r["net_r"])
            peak = max(peak, eq)
            max_dd = max(max_dd, peak - eq)
            if r["outcome"] == "L":
                cur_streak += 1
                max_streak = max(max_streak, cur_streak)
            else:
                cur_streak = 0

        return {
            "trades": total,
            "open_trades": open_count,
            "wins": wins,
            "losses": losses,
            "win_rate_pct": (wins / total) * 100.0,
            "trades_per_30d": trades_per_30d,
            "avg_gross_r": avg_gross_r,
            "avg_fee_r": avg_fee_r,
            "avg_net_r": avg_net_r,
            "cum_net_r": cum_net_r,
            "weighted_net_r": weighted_net_r,
            "cum_pnl_usd": cum_pnl_usd,
            "max_drawdown_r": max_dd,
            "longest_losing_streak": max_streak,
        }

    def build_dashboard_summary(self, specs: list[ModelSpec], initial_capital_usd: float) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            all_rows = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY entry_ts_ms ASC, id ASC").fetchall()]
            started_utc = conn.execute("SELECT v FROM runtime_meta WHERE k='started_at_utc'").fetchone()
            last_poll = conn.execute("SELECT v FROM runtime_meta WHERE k='last_poll_utc'").fetchone()
            last_err = conn.execute("SELECT v FROM runtime_meta WHERE k='last_error'").fetchone()
            live_poll = conn.execute("SELECT v FROM runtime_meta WHERE k='live_price_poll_utc'").fetchone()
            live_err = conn.execute("SELECT v FROM runtime_meta WHERE k='live_price_error'").fetchone()
            snapshots = {r["coin"]: dict(r) for r in conn.execute("SELECT * FROM coin_snapshots").fetchall()}

        closed = [r for r in all_rows if r["status"] == "CLOSED"]
        opened = [r for r in all_rows if r["status"] == "OPEN"]

        start_str = started_utc["v"] if started_utc else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        start_dt = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
        active_days = max((datetime.now(timezone.utc) - start_dt).total_seconds() / 86400.0, 1.0)
        if closed:
            min_ts = min(r["entry_ts_ms"] for r in all_rows)
            max_ts = max((r["exit_ts_ms"] or r["entry_ts_ms"]) for r in all_rows)
            active_days = max(active_days, (max_ts - min_ts) / 86400000.0, 1.0)

        def _merge_coin_snap(coin: str, stats: dict[str, Any], open_rows: list[dict[str, Any]]) -> dict[str, Any]:
            snap = snapshots.get(coin, {})
            snap_price = snap.get("mark_price")
            if snap_price is None and open_rows:
                snap_price = float(open_rows[-1]["mark_price"])
            prev_price = snap.get("prev_mark_price")
            if prev_price is None:
                prev_price = snap_price
            stats["coin"] = coin
            stats["mark_price"] = snap_price
            stats["prev_mark_price"] = prev_price
            stats["last_bar_time"] = snap.get("last_bar_time", "")
            stats["last_bar_ts_ms"] = snap.get("last_bar_ts_ms", 0)
            stats["rsi_1h"] = snap.get("rsi_1h")
            stats["snapshot_updated_utc"] = snap.get("updated_at_utc", "")
            return stats

        per_model = []
        for sp in specs:
            m_closed = [r for r in closed if r["model_key"] == sp.key]
            m_open = [r for r in opened if r["model_key"] == sp.key]
            stats = self._calc_group_stats(m_closed, len(m_open), active_days)

            m_unr_r = sum(float(r["unrealized_r"]) for r in m_open)
            m_w_unr_r = sum(float(r["unrealized_r"]) * float(r["risk_weight"]) for r in m_open)
            m_unr_usd = sum(float(r["unrealized_r"]) * float(r["risk_usd"]) for r in m_open)
            m_equity = initial_capital_usd + stats["cum_pnl_usd"] + m_unr_usd

            m_ordered_closed = sorted(m_closed, key=lambda r: (r["exit_ts_ms"] or 0, r["id"]))
            m_curve = [{"label": "Start", "cum_net_r": 0.0, "weighted_net_r": 0.0, "equity_usd": initial_capital_usd}]
            m_run_r = 0.0
            m_run_wr = 0.0
            m_run_usd = initial_capital_usd
            for r in m_ordered_closed:
                m_run_r += float(r["net_r"])
                m_run_wr += float(r["net_r"]) * float(r["risk_weight"])
                m_run_usd += float(r["pnl_usd"])
                m_curve.append(
                    {
                        "label": r["exit_time"] or r["entry_time"],
                        "trade_uid": r["trade_uid"],
                        "model_name": r["model_name"],
                        "coin": r["coin"],
                        "net_r": round(float(r["net_r"]), 4),
                        "cum_net_r": round(m_run_r, 4),
                        "weighted_net_r": round(m_run_wr, 4),
                        "equity_usd": round(m_run_usd, 2),
                    }
                )

            m_per_coin = []
            for coin in COINS_6:
                mc_closed = [r for r in m_closed if r["coin"] == coin]
                mc_open = [r for r in m_open if r["coin"] == coin]
                mc_stats = self._calc_group_stats(mc_closed, len(mc_open), active_days)
                m_per_coin.append(_merge_coin_snap(coin, mc_stats, mc_open))

            stats.update(
                {
                    "model_key": sp.key,
                    "model_name": sp.display_name,
                    "role": sp.role,
                    "risk_weight": sp.risk_weight,
                    "trail_rule": sp.trail_rule_desc,
                    "initial_capital_usd": initial_capital_usd,
                    "equity_usd": round(m_equity, 2),
                    "unrealized_r": round(m_unr_r, 4),
                    "weighted_unrealized_r": round(m_w_unr_r, 4),
                    "unrealized_usd": round(m_unr_usd, 2),
                    "equity_curve": m_curve,
                    "per_coin": m_per_coin,
                    "rule_details": {
                        "tp_r": sp.config.br_tp_r,
                        "trail_atr_mult": sp.config.br_trail_atr_mult,
                        "trail_activate_r": sp.config.br_trail_activate_r,
                        "min_rsi_1h": sp.config.br_min_rsi_1h,
                        "min_adx_1h": sp.config.br_min_adx_1h,
                        "require_ema50_1h": sp.config.br_require_ema50_1h,
                        "allow_short": sp.config.br_allow_short,
                        "max_trades_per_day": sp.config.br_max_trades_per_day,
                        "cooldown_bars": sp.config.br_cooldown_bars,
                    },
                }
            )
            per_model.append(stats)

        per_coin = []
        for coin in COINS_6:
            c_closed = [r for r in closed if r["coin"] == coin]
            c_open = [r for r in opened if r["coin"] == coin]
            stats = self._calc_group_stats(c_closed, len(c_open), active_days)
            per_coin.append(_merge_coin_snap(coin, stats, c_open))

        overall = self._calc_group_stats(closed, len(opened), active_days)
        unrealized_r = sum(float(r["unrealized_r"]) * float(r["risk_weight"]) for r in opened)
        unrealized_usd = sum(float(r["unrealized_r"]) * float(r["risk_usd"]) for r in opened)
        equity_usd = initial_capital_usd + overall["cum_pnl_usd"] + unrealized_usd

        # Equity curve points ordered by exit time (kept for CLI/legacy compatibility)
        ordered_closed = sorted(closed, key=lambda r: (r["exit_ts_ms"] or 0, r["id"]))
        curve = [{"label": "Start", "cum_net_r": 0.0, "equity_usd": initial_capital_usd}]
        run_r = 0.0
        run_usd = initial_capital_usd
        for r in ordered_closed:
            run_r += float(r["net_r"]) * float(r["risk_weight"])
            run_usd += float(r["pnl_usd"])
            curve.append(
                {
                    "label": r["exit_time"] or r["entry_time"],
                    "trade_uid": r["trade_uid"],
                    "model_name": r["model_name"],
                    "coin": r["coin"],
                    "net_r": round(float(r["net_r"]), 4),
                    "cum_net_r": round(run_r, 4),
                    "equity_usd": round(run_usd, 2),
                }
            )

        return {
            "started_at_utc": start_str,
            "last_poll_utc": last_poll["v"] if last_poll else "Never",
            "last_error": last_err["v"] if last_err else "",
            "live_price_poll_utc": live_poll["v"] if live_poll else "Never",
            "live_price_error": live_err["v"] if live_err else "",
            "initial_capital_usd": initial_capital_usd,
            "equity_usd": equity_usd,
            "unrealized_r": unrealized_r,
            "unrealized_usd": unrealized_usd,
            "overall": overall,
            "per_model": per_model,
            "per_coin": per_coin,
            "equity_curve": curve,
        }
