"""Minimal zero-dependency .env loader and configuration parser."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(env_path: Path) -> dict[str, str]:
    """Parse key=value pairs from .env into a dict and os.environ (without overwriting existing env vars)."""
    parsed: dict[str, str] = {}
    if not env_path.exists():
        return parsed

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        parsed[key] = val
        os.environ.setdefault(key, val)
    return parsed


def _get_str(key: str, default: str | None = None) -> str:
    val = os.environ.get(key)
    if val is None or val == "":
        if default is not None:
            return default
        raise RuntimeError(f"Missing required environment variable: {key}")
    return val


def _get_bool(key: str, default: bool = False) -> bool:
    val = os.environ.get(key)
    if val is None or val == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _get_float(key: str, default: float) -> float:
    val = os.environ.get(key)
    return float(val) if val not in (None, "") else default


def _get_int(key: str, default: int) -> int:
    val = os.environ.get(key)
    return int(val) if val not in (None, "") else default


@dataclass(frozen=True)
class PaperTraderSettings:
    """Runtime settings loaded strictly from .env / environment variables."""

    telegram_enabled: bool
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_alert_on_close: bool
    telegram_alert_on_lifecycle: bool

    dashboard_host: str
    dashboard_port: int
    dashboard_username: str
    dashboard_password: str
    dashboard_session_secret: str

    initial_capital_usd: float
    base_risk_pct: float
    risk_weight_combo2: float
    risk_weight_runner: float
    risk_weight_ctrl02: float

    poll_interval_seconds: int
    lookback_hours: int
    db_path: Path
    pid_path: Path
    log_path: Path
    live_price_poll_seconds: int = 5

    @classmethod
    def from_env(cls, project_dir: Path) -> "PaperTraderSettings":
        load_dotenv(project_dir / ".env")
        return cls(
            telegram_enabled=_get_bool("TELEGRAM_ENABLED", False),
            telegram_bot_token=_get_str("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=_get_str("TELEGRAM_CHAT_ID", ""),
            telegram_alert_on_close=_get_bool("TELEGRAM_ALERT_ON_CLOSE", True),
            telegram_alert_on_lifecycle=_get_bool("TELEGRAM_ALERT_ON_LIFECYCLE", True),
            dashboard_host=_get_str("DASHBOARD_HOST", "127.0.0.1"),
            dashboard_port=_get_int("DASHBOARD_PORT", 8787),
            dashboard_username=_get_str("DASHBOARD_USERNAME"),
            dashboard_password=_get_str("DASHBOARD_PASSWORD"),
            dashboard_session_secret=_get_str("DASHBOARD_SESSION_SECRET"),
            initial_capital_usd=_get_float("PAPER_INITIAL_CAPITAL_USD", 10000.0),
            base_risk_pct=_get_float("PAPER_BASE_RISK_PCT", 0.01),
            risk_weight_combo2=_get_float("RISK_WEIGHT_COMBO2", 1.00),
            risk_weight_runner=_get_float("RISK_WEIGHT_RUNNER", 0.50),
            risk_weight_ctrl02=_get_float("RISK_WEIGHT_CTRL02", 1.00),
            poll_interval_seconds=_get_int("PAPER_POLL_INTERVAL_SECONDS", 60),
            lookback_hours=_get_int("PAPER_LOOKBACK_HOURS", 300),
            db_path=project_dir / _get_str("PAPER_DB_PATH", "state/paper_trading.db"),
            pid_path=project_dir / _get_str("PAPER_PID_PATH", "state/paper_trader.pid"),
            log_path=project_dir / _get_str("PAPER_LOG_PATH", "logs/paper_trader.log"),
            live_price_poll_seconds=max(1, _get_int("LIVE_PRICE_POLL_SECONDS", 5)),
        )
