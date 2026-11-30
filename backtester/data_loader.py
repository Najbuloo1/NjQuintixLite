"""Multi-source public OHLCV downloader with local CSV caching and gap reporting."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


TF_MS = {
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
}

BINANCE_ENDPOINTS = (
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
)
BYBIT_ENDPOINT = "https://api.bybit.com/v5/market/kline"
OKX_ENDPOINT = "https://www.okx.com/api/v5/market/history-candles"

USER_AGENT = "AntigravityBacktester/1.0"


@dataclass
class DataSummary:
    """Metadata and hygiene stats for a loaded OHLCV series."""

    symbol: str
    timeframe: str
    source: str
    candle_count: int
    start_time: str
    end_time: str
    missing_bars: int
    duplicate_bars_removed: int
    cache_path: str


def _symbol_to_binance(symbol: str) -> str:
    return symbol.replace("/", "").upper()


def _symbol_to_okx(symbol: str) -> str:
    return symbol.replace("/", "-").upper()


def _tf_to_bybit(tf: str) -> str:
    return {"15m": "15", "1h": "60"}[tf]


def _tf_to_okx(tf: str) -> str:
    return {"15m": "15m", "1h": "1H"}[tf]


def _http_get_json(url: str, params: dict[str, str | int], timeout: int = 20, max_retries: int = 3):
    """GET JSON with exponential backoff on HTTP 429/5xx or transient errors."""
    query = urllib.parse.urlencode(params)
    full_url = f"{url}?{query}"
    last_err: Exception | None = None

    for attempt in range(max_retries):
        req = urllib.request.Request(full_url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 418, 500, 502, 503, 504):
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else (1.5 ** attempt)
                time.sleep(min(delay, 10.0))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(1.5 ** attempt)

    raise RuntimeError(f"GET {full_url} failed after {max_retries} attempts: {last_err}")


def _fetch_binance(endpoint: str, symbol: str, tf: str, start_ms: int, end_ms: int) -> list[list]:
    """Fetch paginated OHLCV from Binance-compatible klines endpoint."""
    pair = _symbol_to_binance(symbol)
    step_ms = TF_MS[tf]
    cursor = start_ms
    rows: list[list] = []

    while cursor < end_ms:
        data = _http_get_json(
            endpoint,
            {
                "symbol": pair,
                "interval": tf,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1000,
            },
        )
        if not isinstance(data, list) or not data:
            break

        for k in data:
            ts = int(k[0])
            if ts > end_ms:
                continue
            rows.append([ts, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])])

        last_ts = int(data[-1][0])
        if last_ts < cursor:
            break
        cursor = last_ts + step_ms
        if len(data) < 1000:
            break
        time.sleep(0.04)

    return rows


def _fetch_bybit(symbol: str, tf: str, start_ms: int, end_ms: int) -> list[list]:
    """Fetch paginated OHLCV from Bybit v5 spot market endpoint."""
    pair = _symbol_to_binance(symbol)
    interval = _tf_to_bybit(tf)
    step_ms = TF_MS[tf]
    cursor_end = end_ms
    rows: list[list] = []

    while cursor_end > start_ms:
        payload = _http_get_json(
            BYBIT_ENDPOINT,
            {
                "category": "spot",
                "symbol": pair,
                "interval": interval,
                "start": max(start_ms, cursor_end - 1000 * step_ms),
                "end": cursor_end,
                "limit": 1000,
            },
        )
        if payload.get("retCode") != 0:
            raise RuntimeError(f"Bybit error: {payload.get('retMsg')}")
        items = payload.get("result", {}).get("list", [])
        if not items:
            break

        oldest = cursor_end
        for k in items:
            ts = int(k[0])
            if start_ms <= ts <= end_ms:
                rows.append([ts, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])])
            if ts < oldest:
                oldest = ts

        if oldest >= cursor_end:
            break
        cursor_end = oldest - step_ms
        if len(items) < 1000:
            break
        time.sleep(0.05)

    return rows


def _fetch_okx(symbol: str, tf: str, start_ms: int, end_ms: int) -> list[list]:
    """Fetch paginated OHLCV from OKX v5 history-candles endpoint."""
    inst_id = _symbol_to_okx(symbol)
    bar = _tf_to_okx(tf)
    cursor_after = end_ms + 1
    rows: list[list] = []

    while True:
        payload = _http_get_json(
            OKX_ENDPOINT,
            {
                "instId": inst_id,
                "bar": bar,
                "after": cursor_after,
                "limit": 100,
            },
        )
        if str(payload.get("code")) != "0":
            raise RuntimeError(f"OKX error: {payload.get('msg')}")
        items = payload.get("data", [])
        if not items:
            break

        oldest = cursor_after
        for k in items:
            ts = int(k[0])
            if start_ms <= ts <= end_ms:
                rows.append([ts, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])])
            if ts < oldest:
                oldest = ts

        if oldest <= start_ms or oldest >= cursor_after:
            break
        cursor_after = oldest
        time.sleep(0.08)

    return rows


def normalize_ohlcv_df(df: pd.DataFrame, tf: str) -> tuple[pd.DataFrame, int, int]:
    """Sort ascending, remove duplicates, compute missing bar count."""
    if df.empty:
        raise ValueError("OHLCV DataFrame is empty.")

    out = df.copy()
    out["open_time_ms"] = out["open_time_ms"].astype("int64")
    before_len = len(out)
    out = out.drop_duplicates(subset=["open_time_ms"], keep="last")
    dups_removed = before_len - len(out)
    out = out.sort_values("open_time_ms").reset_index(drop=True)

    for col in ("open", "high", "low", "close", "volume"):
        out[col] = out[col].astype("float64")

    out["timestamp"] = pd.to_datetime(out["open_time_ms"], unit="ms", utc=True)

    step_ms = TF_MS[tf]
    diffs = out["open_time_ms"].diff().dropna()
    missing_bars = int(((diffs / step_ms).round() - 1).clip(lower=0).sum())

    return out[["open_time_ms", "timestamp", "open", "high", "low", "close", "volume"]], missing_bars, dups_removed


def cache_file_path(data_dir: Path, symbol: str, tf: str) -> Path:
    safe_sym = symbol.replace("/", "_").upper()
    return data_dir / f"{safe_sym}_{tf}.csv"


def load_or_download_ohlcv(
    symbol: str,
    tf: str,
    history_days: int,
    data_dir: Path,
    refresh: bool = False,
    now_ms: int | None = None,
) -> tuple[pd.DataFrame, DataSummary]:
    """Load cached CSV if available (unless refresh=True); otherwise download from public APIs."""
    data_dir.mkdir(parents=True, exist_ok=True)
    cpath = cache_file_path(data_dir, symbol, tf)

    if cpath.exists() and not refresh:
        raw = pd.read_csv(cpath)
        df, missing_bars, dups = normalize_ohlcv_df(raw, tf)
        summary = DataSummary(
            symbol=symbol,
            timeframe=tf,
            source="cache",
            candle_count=len(df),
            start_time=df["timestamp"].iloc[0].isoformat(),
            end_time=df["timestamp"].iloc[-1].isoformat(),
            missing_bars=missing_bars,
            duplicate_bars_removed=dups,
            cache_path=str(cpath),
        )
        return df, summary

    end_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    step_ms = TF_MS[tf]
    end_ms = (end_ms // step_ms) * step_ms - step_ms
    start_ms = end_ms - history_days * 24 * 60 * 60 * 1000

    errors: list[str] = []
    rows: list[list] = []
    source_used = ""

    sources = [
        ("binance_vision", lambda: _fetch_binance(BINANCE_ENDPOINTS[0], symbol, tf, start_ms, end_ms)),
        ("binance_spot", lambda: _fetch_binance(BINANCE_ENDPOINTS[1], symbol, tf, start_ms, end_ms)),
        ("bybit_spot", lambda: _fetch_bybit(symbol, tf, start_ms, end_ms)),
        ("okx_spot", lambda: _fetch_okx(symbol, tf, start_ms, end_ms)),
    ]

    for name, fetcher in sources:
        try:
            candidate = fetcher()
            if candidate:
                rows = candidate
                source_used = name
                break
            errors.append(f"{name}: returned 0 candles")
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    if not rows:
        raise RuntimeError(
            f"Failed to download {symbol} {tf} from all public sources. Details:\n  - "
            + "\n  - ".join(errors)
        )

    raw_df = pd.DataFrame(rows, columns=["open_time_ms", "open", "high", "low", "close", "volume"])
    df, missing_bars, dups = normalize_ohlcv_df(raw_df, tf)

    df_to_save = df.copy()
    df_to_save["timestamp"] = df_to_save["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    df_to_save.to_csv(cpath, index=False)

    summary = DataSummary(
        symbol=symbol,
        timeframe=tf,
        source=source_used,
        candle_count=len(df),
        start_time=df["timestamp"].iloc[0].isoformat(),
        end_time=df["timestamp"].iloc[-1].isoformat(),
        missing_bars=missing_bars,
        duplicate_bars_removed=dups,
        cache_path=str(cpath),
    )
    return df, summary
