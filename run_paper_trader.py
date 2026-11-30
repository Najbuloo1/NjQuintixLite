"""Detached service manager & foreground CLI for the 3-model paper trader and web dashboard."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from paper_trader.dashboard import make_dashboard_server
from paper_trader.env import PaperTraderSettings
from paper_trader.models import build_model_specs
from paper_trader.runner import refresh_live_display_prices, run_poll_cycle
from paper_trader.storage import PaperStorage
from paper_trader.telegram_client import TelegramAlerter

PROJECT_DIR = Path(__file__).resolve().parent


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid(pid_path: Path) -> int | None:
    if not pid_path.exists():
        return None
    try:
        return int(pid_path.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _kill_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.kill(pid, signal.SIGTERM)


def cmd_start(settings: PaperTraderSettings, seed_bars: int = 0) -> int:
    existing = _read_pid(settings.pid_path)
    if existing and _is_pid_running(existing):
        print(f"Paper trader is already running (PID {existing}) at http://{settings.dashboard_host}:{settings.dashboard_port}")
        return 0

    settings.pid_path.parent.mkdir(parents=True, exist_ok=True)
    settings.log_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, str(Path(__file__).resolve()), "run"]
    if seed_bars > 0:
        cmd.extend(["--seed-bars", str(seed_bars)])

    log_file = settings.log_path.open("a", encoding="utf-8", buffering=1)
    child_env = os.environ.copy()
    child_env["PYTHONUNBUFFERED"] = "1"
    kwargs: dict = {
        "cwd": str(PROJECT_DIR),
        "stdin": subprocess.DEVNULL,
        "stdout": log_file,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
        "env": child_env,
    }
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_BREAKAWAY_FROM_JOB = 0x01000000
        try:
            kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError:
            kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen(cmd, **kwargs)
    else:
        kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
    log_file.close()
    settings.pid_path.write_text(str(proc.pid), encoding="utf-8")

    # Wait briefly to confirm HTTP health endpoint responds
    health_url = f"http://{settings.dashboard_host}:{settings.dashboard_port}/health"
    healthy = False
    for _ in range(25):
        time.sleep(0.25)
        if not _is_pid_running(proc.pid):
            break
        try:
            with urllib.request.urlopen(health_url, timeout=2) as resp:
                if resp.status == 200:
                    healthy = True
                    break
        except Exception:
            continue

    if not healthy:
        print(f"Failed to confirm paper trader startup (PID {proc.pid}). Check log: {settings.log_path}")
        return 1

    print(f"Paper trader started detached (PID {proc.pid})")
    print(f"Dashboard URL: http://{settings.dashboard_host}:{settings.dashboard_port}")
    print(f"Log file:      {settings.log_path}")
    print(f"State DB:      {settings.db_path}")
    return 0


def cmd_stop(settings: PaperTraderSettings) -> int:
    pid = _read_pid(settings.pid_path)
    if not pid or not _is_pid_running(pid):
        if settings.pid_path.exists():
            settings.pid_path.unlink(missing_ok=True)
        print("Paper trader is not running.")
        return 0

    _kill_pid(pid)
    for _ in range(20):
        if not _is_pid_running(pid):
            break
        time.sleep(0.2)
    settings.pid_path.unlink(missing_ok=True)
    print(f"Stopped paper trader (PID {pid}).")
    return 0


def cmd_status(settings: PaperTraderSettings) -> int:
    pid = _read_pid(settings.pid_path)
    running = bool(pid and _is_pid_running(pid))
    health_ok = False
    if running:
        try:
            with urllib.request.urlopen(f"http://{settings.dashboard_host}:{settings.dashboard_port}/health", timeout=2) as resp:
                health_ok = resp.status == 200
        except Exception:
            health_ok = False

    print(f"Process Running: {running} (PID={pid})")
    print(f"Dashboard Health: {'OK' if health_ok else 'DOWN'} (http://{settings.dashboard_host}:{settings.dashboard_port})")
    if settings.db_path.exists():
        storage = PaperStorage(settings.db_path)
        specs = build_model_specs(settings)
        summary = storage.build_dashboard_summary(specs, settings.initial_capital_usd)
        ov = summary["overall"]
        print(
            f"Portfolio: Equity=${summary['equity_usd']:.2f} | Open={ov['open_trades']} | Closed={ov['trades']} | "
            f"CumNetR={ov['cum_net_r']:+.3f}R | LastPoll={summary['last_poll_utc']}"
        )
    return 0 if (running and health_ok) else 1


def cmd_once(settings: PaperTraderSettings, seed_bars: int = 0, send_alerts: bool = True) -> int:
    storage = PaperStorage(settings.db_path)
    if not storage.get_meta("started_at_utc"):
        storage.set_meta("started_at_utc", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    specs = build_model_specs(settings)
    alerter = TelegramAlerter(settings)
    res = run_poll_cycle(specs, storage, settings, alerter, seed_bars=seed_bars, send_alerts=send_alerts)
    print(json.dumps(res))
    return 0 if res["errors"] == 0 else 1


def cmd_run(settings: PaperTraderSettings, seed_bars: int = 0) -> int:
    settings.pid_path.parent.mkdir(parents=True, exist_ok=True)
    settings.pid_path.write_text(str(os.getpid()), encoding="utf-8")
    storage = PaperStorage(settings.db_path)
    if not storage.get_meta("started_at_utc"):
        storage.set_meta("started_at_utc", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    specs = build_model_specs(settings)
    alerter = TelegramAlerter(settings)

    server = make_dashboard_server(settings, storage, specs)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    stop_event = threading.Event()

    def _live_price_loop() -> None:
        interval = max(1, settings.live_price_poll_seconds)
        while not stop_event.is_set():
            try:
                refresh_live_display_prices(storage)
            except Exception as exc:
                storage.set_meta("live_price_error", str(exc))
            stop_event.wait(timeout=interval)

    price_thread = threading.Thread(target=_live_price_loop, daemon=True)
    price_thread.start()

    def _handle_sig(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    storage.log_event(
        "INFO",
        "system",
        f"Paper trader started on http://{settings.dashboard_host}:{settings.dashboard_port} (Telegram={'ON' if alerter.is_configured else 'OFF'})",
    )
    alerter.send_lifecycle(
        "STARTED",
        f"3-Model Paper Trader active on http://{settings.dashboard_host}:{settings.dashboard_port}",
    )

    first_cycle = True
    try:
        while not stop_event.is_set():
            cur_seed = seed_bars if first_cycle else 0
            # Never blast historical alerts if seeding initial bars; only alert on live forward cycles
            send_alerts = not (first_cycle and seed_bars > 0)
            res = run_poll_cycle(specs, storage, settings, alerter, seed_bars=cur_seed, send_alerts=send_alerts)
            print(
                f"[{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}] "
                f"poll complete opened={res['opened']} closed={res['closed']} errors={res['errors']}",
                flush=True,
            )
            first_cycle = False
            stop_event.wait(timeout=max(10, settings.poll_interval_seconds))
    finally:
        server.shutdown()
        server.server_close()
        settings.pid_path.unlink(missing_ok=True)
        storage.log_event("INFO", "system", "Paper trader stopped cleanly.")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="3-Model Paper Trader & Authenticated Dashboard Manager")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Start detached background paper trader + dashboard")
    p_start.add_argument("--seed-bars", type=int, default=0, help="Optional initial closed 1H bars to replay without alerts")

    sub.add_parser("stop", help="Stop detached background service")
    sub.add_parser("status", help="Check detached service & portfolio status")

    p_restart = sub.add_parser("restart", help="Restart detached background service")
    p_restart.add_argument("--seed-bars", type=int, default=0, help="Optional initial closed 1H bars to replay without alerts")

    p_run = sub.add_parser("run", help="Run in foreground (internal/debug)")
    p_run.add_argument("--seed-bars", type=int, default=0)

    p_once = sub.add_parser("once", help="Run one closed-bar poll cycle and exit")
    p_once.add_argument("--seed-bars", type=int, default=0)
    p_once.add_argument("--no-alerts", action="store_true")

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = PaperTraderSettings.from_env(PROJECT_DIR)

    if args.command == "start":
        return cmd_start(settings, seed_bars=args.seed_bars)
    if args.command == "stop":
        return cmd_stop(settings)
    if args.command == "status":
        return cmd_status(settings)
    if args.command == "restart":
        cmd_stop(settings)
        return cmd_start(settings, seed_bars=args.seed_bars)
    if args.command == "run":
        return cmd_run(settings, seed_bars=args.seed_bars)
    if args.command == "once":
        return cmd_once(settings, seed_bars=args.seed_bars, send_alerts=not args.no_alerts)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
