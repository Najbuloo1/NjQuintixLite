"""Unit tests for 3-model paper trader, Telegram deduplication, SQLite state, and dashboard auth."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

from backtester.data_loader import TF_MS
from paper_trader.dashboard import make_dashboard_server, sign_session_token, verify_session_token
from paper_trader.env import PaperTraderSettings, load_dotenv
from paper_trader.models import COINS_6, build_model_specs
from paper_trader.runner import evaluate_coin_bars_for_model
from paper_trader.storage import PaperStorage
from paper_trader.telegram_client import TelegramAlerter


def _test_settings(tmp_dir: Path) -> PaperTraderSettings:
    return PaperTraderSettings(
        telegram_enabled=True,
        telegram_bot_token="test-token",
        telegram_chat_id="12345",
        telegram_alert_on_close=True,
        telegram_alert_on_lifecycle=False,
        dashboard_host="127.0.0.1",
        dashboard_port=0,
        dashboard_username="alice",
        dashboard_password="secret-password",
        dashboard_session_secret="0123456789abcdef0123456789abcdef",
        initial_capital_usd=10000.0,
        base_risk_pct=0.01,
        risk_weight_combo2=1.0,
        risk_weight_runner=0.5,
        risk_weight_ctrl02=1.0,
        poll_interval_seconds=60,
        lookback_hours=300,
        db_path=tmp_dir / "paper.db",
        pid_path=tmp_dir / "paper.pid",
        log_path=tmp_dir / "paper.log",
    )


class _RecordingAlerter(TelegramAlerter):
    def __init__(self, settings: PaperTraderSettings) -> None:
        super().__init__(settings)
        self.sent_messages: list[str] = []

    def send_text(self, text: str) -> tuple[bool, str]:
        self.sent_messages.append(text)
        return True, "ok"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PaperTraderTests(unittest.TestCase):
    def test_dotenv_loader_and_model_specs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / ".env").write_text(
                "# comment\n"
                "TELEGRAM_ENABLED=false\n"
                "DASHBOARD_USERNAME='user1'\n"
                'DASHBOARD_PASSWORD="pw1"\n'
                "DASHBOARD_SESSION_SECRET=sec123\n"
                "RISK_WEIGHT_RUNNER=0.35\n",
                encoding="utf-8",
            )
            env_backup = {k: os.environ.get(k) for k in ("TELEGRAM_ENABLED", "DASHBOARD_USERNAME", "DASHBOARD_PASSWORD", "DASHBOARD_SESSION_SECRET", "RISK_WEIGHT_RUNNER")}
            for k in env_backup:
                os.environ.pop(k, None)
            try:
                parsed = load_dotenv(p / ".env")
                self.assertEqual(parsed["DASHBOARD_USERNAME"], "user1")
                settings = PaperTraderSettings.from_env(p)
                self.assertFalse(settings.telegram_enabled)
                self.assertAlmostEqual(settings.risk_weight_runner, 0.35)
                self.assertEqual(settings.live_price_poll_seconds, 5)
                specs = build_model_specs(settings)
                self.assertEqual([s.key for s in specs], ["combo2", "runner", "ctrl_02"])
                self.assertEqual(specs[0].config.br_trail_atr_mult, 2.40)
                self.assertEqual(specs[0].config.br_min_rsi_1h, 58.0)
                self.assertEqual(specs[1].config.br_trail_atr_mult, 3.50)
                self.assertEqual(specs[1].config.br_trail_activate_r, 2.50)
                self.assertEqual(specs[2].config.br_min_rsi_1h, 0.0)
                for sp in specs:
                    self.assertEqual(sp.config.coins, COINS_6)
                    self.assertFalse(sp.config.br_allow_short)
            finally:
                for k, v in env_backup.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_live_closed_bar_eval_and_deduplicated_telegram_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings = _test_settings(Path(td))
            storage = PaperStorage(settings.db_path)
            alerter = _RecordingAlerter(settings)
            specs = build_model_specs(settings)
            combo2 = specs[0]

            # Build 260 1H bars (>200h for 50x4H EMA warmup) with steady uptrend then breakout + retest on bar 257
            start_ms = (1_700_000_000_000 // (4 * TF_MS["1h"])) * (4 * TF_MS["1h"])
            rows = []
            for i in range(260):
                ts = start_ms + i * TF_MS["1h"]
                c = 100.0 + i * 0.25
                rows.append(
                    {
                        "open_time_ms": ts,
                        "timestamp": pd.to_datetime(ts, unit="ms", utc=True),
                        "open": c - 0.1,
                        "high": c + 0.3,
                        "low": c - 0.3,
                        "close": c,
                        "volume": 1000.0,
                    }
                )
            # Breakout at bar 255 above prior 16 highs (~164.05), retest & strong bullish close at bar 257
            lvl = max(r["high"] for r in rows[255 - 16 : 255])
            rows[255]["open"] = lvl - 0.2
            rows[255]["high"] = lvl + 2.5
            rows[255]["low"] = lvl - 0.3
            rows[255]["close"] = lvl + 2.0
            rows[256]["open"] = lvl + 2.0
            rows[256]["high"] = lvl + 2.1
            rows[256]["low"] = lvl + 1.0
            rows[256]["close"] = lvl + 1.1
            rows[257]["open"] = lvl + 0.3
            rows[257]["high"] = lvl + 2.6
            rows[257]["low"] = lvl - 0.2
            rows[257]["close"] = lvl + 2.5
            # Bar 258 rallies strongly; bar 259 stays above SL
            rows[258]["open"] = lvl + 2.5
            rows[258]["high"] = lvl + 6.0
            rows[258]["low"] = lvl + 2.4
            rows[258]["close"] = lvl + 5.8
            rows[259]["open"] = lvl + 5.8
            rows[259]["high"] = lvl + 6.2
            rows[259]["low"] = lvl + 5.0
            rows[259]["close"] = lvl + 5.5

            df = pd.DataFrame(rows)
            # Initialize forward-live pointer at bar 254 (simulating live run starting before breakout)
            storage.save_model_state(combo2.key, "SOL/USDT", int(df["open_time_ms"].iat[254]), None, {})

            res1 = evaluate_coin_bars_for_model(df, combo2, "SOL/USDT", storage, settings, alerter, mark_price=lvl + 5.5)
            self.assertEqual(res1["opened"], 1)
            self.assertEqual(len(alerter.sent_messages), 1)
            self.assertIn("SOL/USDT", alerter.sent_messages[0])
            self.assertIn("combo2", alerter.sent_messages[0])
            self.assertIn("Entry Price:", alerter.sent_messages[0])

            # Re-evaluating the exact same bars must NOT duplicate the trade or Telegram alert
            res2 = evaluate_coin_bars_for_model(df, combo2, "SOL/USDT", storage, settings, alerter, mark_price=lvl + 5.6)
            self.assertEqual(res2["opened"], 0)
            self.assertEqual(len(alerter.sent_messages), 1)

    def test_dashboard_auth_and_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings = _test_settings(Path(td))
            storage = PaperStorage(settings.db_path)
            specs = build_model_specs(settings)

            token = sign_session_token("alice", settings.dashboard_session_secret)
            self.assertTrue(verify_session_token(token, "alice", settings.dashboard_session_secret))
            self.assertFalse(verify_session_token(token + "x", "alice", settings.dashboard_session_secret))
            self.assertFalse(verify_session_token(token, "bob", settings.dashboard_session_secret))

            server = make_dashboard_server(settings, storage, specs)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            opener = urllib.request.build_opener(_NoRedirect)
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. Health check public
                with opener.open(f"{base}/health") as r:
                    self.assertEqual(r.status, 200)

                # 2. Unauthenticated API returns 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(f"{base}/api/summary")
                self.assertEqual(ctx.exception.code, 401)
                ctx.exception.close()

                # 3. Wrong login rejected 401
                bad_body = urllib.parse.urlencode({"username": "alice", "password": "wrong"}).encode()
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    opener.open(urllib.request.Request(f"{base}/login", data=bad_body, method="POST"))
                self.assertEqual(ctx2.exception.code, 401)
                ctx2.exception.close()

                # 4. Valid login sets cookie and allows /api/summary and /api/trades
                good_body = urllib.parse.urlencode({"username": "alice", "password": "secret-password"}).encode()
                try:
                    opener.open(urllib.request.Request(f"{base}/login", data=good_body, method="POST"))
                    self.fail("Expected 302 redirect on successful login")
                except urllib.error.HTTPError as redir:
                    self.assertEqual(redir.code, 302)
                    set_cookie = redir.headers.get("Set-Cookie", "")
                    redir.close()
                    self.assertIn("HttpOnly", set_cookie)
                    cookie_val = set_cookie.split(";", 1)[0]

                req_sum = urllib.request.Request(f"{base}/api/summary", headers={"Cookie": cookie_val})
                with opener.open(req_sum) as r_sum:
                    self.assertEqual(r_sum.status, 200)
                    payload = json.loads(r_sum.read().decode("utf-8"))
                    self.assertEqual(len(payload["per_model"]), 3)
                    self.assertEqual(len(payload["per_coin"]), 6)
                    self.assertIn("system", payload)
                    self.assertEqual(payload["system"]["poll_interval_seconds"], 60)
                    self.assertEqual(payload["system"]["live_price_poll_seconds"], 5)
                    self.assertTrue(payload["system"]["telegram_configured"])
                    for m in payload["per_model"]:
                        self.assertIn("equity_curve", m)
                        self.assertEqual(len(m["per_coin"]), 6)
                        self.assertIn("equity_usd", m)

                # 5. Authenticated / serves strictly separated NJQuintix multi-tab UI (no COMBINED PORTFOLIO)
                req_root = urllib.request.Request(f"{base}/", headers={"Cookie": cookie_val})
                with opener.open(req_root) as r_root:
                    self.assertEqual(r_root.status, 200)
                    page = r_root.read().decode("utf-8")
                    self.assertNotIn("COMBINED PORTFOLIO", page)
                    for marker in (
                        "data-tab=\"dashboard\"",
                        "data-tab=\"models\"",
                        "data-tab=\"coins\"",
                        "data-tab=\"open-trades\"",
                        "data-tab=\"trade-history\"",
                        "data-tab=\"system\"",
                        "AUTO PAPER EXECUTION: ACTIVE",
                        "PAPER MODE: ACTIVE",
                        "LIVE ORDERS: DISABLED",
                        "modelScorecards",
                        "chartModelSwitcher",
                        "modelsTabSwitcher",
                        "coinsModelFilter",
                        "coinStrip",
                        "clockBadge",
                        "pollBadge",
                    ):
                        self.assertIn(marker, page)

                # 6. Coin snapshot persistence, 5s display-only mark updates, and trade enrichment
                storage.upsert_coin_snapshot("BTC/USDT", 95123.45, "2026-11-30T13:00:00Z", 1_796_043_600_000, 61.25)
                storage.insert_open_trade(
                    {
                        "trade_uid": "combo2-BTCUSDT-1796043600000",
                        "model_key": "combo2",
                        "model_name": "combo2",
                        "coin": "BTC/USDT",
                        "side": "LONG",
                        "entry_time": "2026-11-30T13:00:00Z",
                        "entry_ts_ms": 1_796_043_600_000,
                        "entry_price": 95000.0,
                        "initial_sl": 94000.0,
                        "current_sl": 94000.0,
                        "tp_price": 103000.0,
                        "peak_price": 95200.0,
                        "trail_rule": "TP 8.0R",
                        "risk_quote": 1000.0,
                        "risk_weight": 1.0,
                        "risk_usd": 100.0,
                        "notional_usd": 9500.0,
                    }
                )
                storage.update_coin_display_price("BTC/USDT", 95500.0)
                storage.update_open_display_marks("BTC/USDT", 95500.0)
                storage.log_event("INFO", "system", "Snapshot test event")

                with opener.open(urllib.request.Request(f"{base}/api/summary", headers={"Cookie": cookie_val})) as r_sum2:
                    p2 = json.loads(r_sum2.read().decode("utf-8"))
                    btc = next(c for c in p2["per_coin"] if c["coin"] == "BTC/USDT")
                    self.assertAlmostEqual(btc["mark_price"], 95500.0)
                    self.assertAlmostEqual(btc["prev_mark_price"], 95123.45)
                    self.assertAlmostEqual(btc["rsi_1h"], 61.25)
                    self.assertEqual(btc["last_bar_time"], "2026-11-30T13:00:00Z")
                    combo2_summary = next(m for m in p2["per_model"] if m["model_key"] == "combo2")
                    self.assertAlmostEqual(combo2_summary["unrealized_r"], 0.5)
                    self.assertAlmostEqual(combo2_summary["equity_usd"], 10050.0)

                with opener.open(urllib.request.Request(f"{base}/api/trades?status=OPEN", headers={"Cookie": cookie_val})) as r_tr:
                    trades = json.loads(r_tr.read().decode("utf-8"))
                    self.assertEqual(len(trades), 1)
                    self.assertAlmostEqual(trades[0]["current_sl"], 94000.0)
                    self.assertEqual(trades[0]["trail_active"], 0)
                    self.assertGreater(trades[0]["est_fee_r"], 0.0)
                    self.assertIn("duration_seconds", trades[0])

                with opener.open(urllib.request.Request(f"{base}/api/events?limit=10", headers={"Cookie": cookie_val})) as r_ev:
                    events = json.loads(r_ev.read().decode("utf-8"))
                    self.assertEqual(len(events), 1)
                    self.assertEqual(events[0]["message"], "Snapshot test event")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
