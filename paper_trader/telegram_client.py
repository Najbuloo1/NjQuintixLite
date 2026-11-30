"""Zero-dependency Telegram Bot API alerter with deduplicated lifecycle formatting."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

from .env import PaperTraderSettings


class TelegramAlerter:
    """Sends formatted Telegram messages using credentials loaded from .env."""

    def __init__(self, settings: PaperTraderSettings) -> None:
        self.enabled = settings.telegram_enabled
        self.bot_token = settings.telegram_bot_token
        self.chat_id = settings.telegram_chat_id
        self.alert_on_close = settings.telegram_alert_on_close
        self.alert_on_lifecycle = settings.telegram_alert_on_lifecycle

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.bot_token and self.chat_id)

    def send_text(self, text: str) -> tuple[bool, str]:
        """POST sendMessage to Telegram Bot API; returns (ok, detail)."""
        if not self.is_configured:
            return False, "Telegram disabled or credentials missing in .env"

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = json.dumps({"chat_id": self.chat_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                if body.get("ok"):
                    return True, "sent"
                return False, f"Telegram API returned ok=false: {body}"
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            return False, str(exc)

    def format_trade_open(self, trade: dict[str, Any]) -> str:
        local_now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        return (
            f"[PAPER TRADE OPEN]\n"
            f"Trade ID: {trade['trade_uid']}\n"
            f"Model: {trade['model_name']}\n"
            f"Coin: {trade['coin']} | Side: {trade['side']}\n"
            f"Entry Price: {trade['entry_price']:.6f}\n"
            f"Stop Loss: {trade['initial_sl']:.6f}\n"
            f"Take Profit / Trail: {trade['tp_price']:.6f} ({trade['trail_rule']})\n"
            f"Risk Allocation: {trade['risk_weight']:.2f}R (${trade['risk_usd']:.2f} risk | ${trade['notional_usd']:.2f} notional)\n"
            f"Time (UTC): {trade['entry_time']}\n"
            f"Time (Local): {local_now}"
        )

    def format_trade_close(self, trade: dict[str, Any]) -> str:
        local_now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        return (
            f"[PAPER TRADE CLOSED - {trade['outcome']} ({trade['exit_reason']})]\n"
            f"Trade ID: {trade['trade_uid']}\n"
            f"Model: {trade['model_name']} | Coin: {trade['coin']} ({trade['side']})\n"
            f"Entry: {trade['entry_price']:.6f} -> Exit: {trade['exit_price']:.6f}\n"
            f"Gross R: {trade['gross_r']:+.3f}R | Fee R: -{trade['fee_r']:.3f}R | Net R: {trade['net_r']:+.3f}R\n"
            f"PnL: ${trade['pnl_usd']:+.2f} ({trade['risk_weight']:.2f}R weight)\n"
            f"Exit (UTC): {trade['exit_time']} | Local: {local_now}"
        )

    def send_trade_open(self, trade: dict[str, Any]) -> tuple[bool, str]:
        return self.send_text(self.format_trade_open(trade))

    def send_trade_close(self, trade: dict[str, Any]) -> tuple[bool, str]:
        if not self.alert_on_close:
            return False, "close alerts disabled"
        return self.send_text(self.format_trade_close(trade))

    def send_lifecycle(self, title: str, detail: str) -> tuple[bool, str]:
        if not self.alert_on_lifecycle:
            return False, "lifecycle alerts disabled"
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.send_text(f"[PAPER TRADER - {title}]\nTime (UTC): {now_utc}\n{detail}")
