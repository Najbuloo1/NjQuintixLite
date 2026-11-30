"""Authenticated HTTP web dashboard for the 3-model paper-trading system."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import time
import urllib.parse
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from backtester.engine import compute_fee_r

from .env import PaperTraderSettings
from .models import COINS_6, ModelSpec
from .storage import PaperStorage

COOKIE_NAME = "pt_session"
SESSION_TTL_SECONDS = 12 * 3600


def sign_session_token(username: str, secret: str, expires_at: int | None = None) -> str:
    """Create an HMAC-SHA256 signed session token."""
    exp = expires_at if expires_at is not None else int(time.time()) + SESSION_TTL_SECONDS
    payload = f"{username}:{exp}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    raw = f"{payload}:{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def verify_session_token(token: str, expected_username: str, secret: str, now_ts: int | None = None) -> bool:
    """Verify session token signature, username, and expiration in constant time."""
    if not token:
        return False
    try:
        decoded = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        parts = decoded.split(":")
        if len(parts) != 3:
            return False
        user, exp_str, sig = parts
        exp = int(exp_str)
    except Exception:
        return False

    cur = now_ts if now_ts is not None else int(time.time())
    if cur > exp or not hmac.compare_digest(user, expected_username):
        return False

    expected_sig = hmac.new(secret.encode("utf-8"), f"{user}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected_sig)


def _render_login_page(error_msg: str = "") -> str:
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>NJQuintix — Paper Trading Login</title>
<style>
  :root {{ --bg:#060911; --card:#0c1322; --border:#1c2740; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif;
         background:radial-gradient(circle at top,#111d36 0%,var(--bg) 58%); color:var(--text);
         display:flex; align-items:center; justify-content:center; min-height:100vh; padding:16px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:32px;
           width:100%; max-width:390px; box-shadow:0 24px 64px rgba(0,0,0,.6); }}
  .brand {{ display:flex; align-items:center; gap:10px; margin-bottom:8px; }}
  .logo {{ padding:3px 8px; border-radius:6px; font-size:11px; font-weight:800; letter-spacing:.06em;
           background:rgba(56,189,248,.14); color:#7dd3fc; border:1px solid rgba(56,189,248,.35); }}
  h1 {{ margin:0; font-size:20px; font-weight:700; color:#f8fafc; letter-spacing:-.01em; }}
  p {{ margin:0 0 22px; font-size:13px; color:var(--muted); line-height:1.45; }}
  code {{ background:#162036; padding:2px 6px; border-radius:4px; font-size:12px; color:#cbd5e1; }}
  label {{ display:block; font-size:12px; font-weight:600; color:#cbd5e1; margin-bottom:6px; }}
  input {{ width:100%; padding:10px 12px; border-radius:8px; border:1px solid #2b3b5c;
           background:#070c16; color:#f8fafc; margin-bottom:16px; font-size:14px; outline:none; transition:border-color .15s; }}
  input:focus {{ border-color:var(--accent); }}
  button {{ width:100%; padding:11px; border:0; border-radius:8px; background:#0284c7; color:#fff;
            font-weight:700; font-size:14px; cursor:pointer; transition:background .15s; }}
  button:hover {{ background:#0369a1; }}
  .err {{ background:rgba(127,29,29,.45); border:1px solid #dc2626; color:#fecaca; padding:10px 12px; border-radius:8px;
          font-size:13px; margin-bottom:16px; }}
</style>
</head>
<body>
  <form class="card" method="POST" action="/login">
    <div class="brand"><span class="logo">NJQUINTIX</span><h1>Paper Trading Desk</h1></div>
    <p>Sign in with your <code>.env</code> credentials to access the 3-model live monitor.</p>
    {err_html}
    <label for="username">Username</label>
    <input id="username" name="username" type="text" autocomplete="username" required />
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required />
    <button type="submit">Sign In</button>
  </form>
</body>
</html>"""


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>NJQuintix — 3-Model Paper Trading Desk</title>
<style>
  :root {
    --bg:#060911;
    --bg-elev:#0b111e;
    --panel:#0e1627;
    --panel-2:#142038;
    --border:#1d2b47;
    --border-soft:#152036;
    --text:#e2e8f0;
    --text-strong:#f8fafc;
    --muted:#94a3b8;
    --dim:#64748b;
    --green:#10b981;
    --green-soft:rgba(16,185,129,.14);
    --red:#ef4444;
    --red-soft:rgba(239,68,68,.14);
    --cyan:#38bdf8;
    --cyan-soft:rgba(56,189,248,.14);
    --blue:#3b82f6;
    --blue-soft:rgba(59,130,246,.16);
    --violet:#a855f7;
    --violet-soft:rgba(168,85,247,.16);
    --amber:#f59e0b;
    --amber-soft:rgba(245,158,11,.15);
    --radius:12px;
  }
  * { box-sizing:border-box; }
  html, body { margin:0; padding:0; background:var(--bg); color:var(--text); }
  body {
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif;
    font-size:13.5px;
    line-height:1.45;
    -webkit-font-smoothing:antialiased;
  }
  .num, td.num, th.num, .sc-val, .coin-price { font-variant-numeric:tabular-nums; }
  .mono { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
  .pos { color:var(--green); }
  .neg { color:var(--red); }
  .warn { color:var(--amber); }
  .muted { color:var(--muted); }

  .shell { max-width:1480px; margin:0 auto; padding:0 20px 38px; }

  /* Sticky Top Header + Status Strip + Tabs */
  .header-sticky {
    position:sticky; top:0; z-index:40;
    background:rgba(6,9,17,.94); backdrop-filter:blur(12px);
    border-bottom:1px solid var(--border);
    margin:0 -20px 18px; padding:12px 20px 0;
  }
  .topbar {
    display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center;
    gap:12px; margin-bottom:10px;
  }
  .brand-wrap { display:flex; align-items:center; gap:12px; min-width:0; }
  .brand-mark {
    padding:4px 9px; border-radius:7px; font-size:11px; font-weight:800; letter-spacing:.07em;
    background:linear-gradient(135deg,rgba(56,189,248,.2),rgba(16,185,129,.16));
    color:#7dd3fc; border:1px solid rgba(56,189,248,.35); flex-shrink:0;
  }
  .title-block h1 { margin:0; font-size:18px; font-weight:700; color:var(--text-strong); letter-spacing:-.015em; }
  .title-block .sub { font-size:12px; color:var(--muted); margin-top:2px; font-variant-numeric:tabular-nums; }

  .header-controls { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
  .badge {
    display:inline-flex; align-items:center; gap:6px;
    padding:5px 10px; border-radius:999px; font-size:11.5px; font-weight:600;
    border:1px solid var(--border); background:var(--panel); color:var(--text);
    white-space:nowrap; font-variant-numeric:tabular-nums;
  }
  .badge-tg-on { border-color:rgba(16,185,129,.35); background:var(--green-soft); color:#6ee7b7; }
  .badge-tg-off { border-color:rgba(245,158,11,.35); background:var(--amber-soft); color:#fcd34d; }
  .clock-sep { color:var(--dim); }

  /* Telemetry Status Strip */
  .status-strip {
    display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px;
    padding:7px 12px; margin-bottom:10px; border-radius:9px;
    background:var(--bg-elev); border:1px solid var(--border-soft); font-size:11.5px;
  }
  .status-left, .status-right { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
  .sys-chip {
    display:inline-flex; align-items:center; gap:6px; padding:3px 9px; border-radius:6px;
    font-weight:700; letter-spacing:.03em; font-size:11px; white-space:nowrap;
  }
  .chip-active { background:var(--green-soft); color:#6ee7b7; border:1px solid rgba(16,185,129,.32); }
  .chip-paper { background:var(--cyan-soft); color:#7dd3fc; border:1px solid rgba(56,189,248,.32); }
  .chip-disabled { background:rgba(100,116,139,.16); color:#cbd5e1; border:1px solid rgba(100,116,139,.3); }
  .chip-err { background:var(--red-soft); color:#fca5a5; border:1px solid rgba(239,68,68,.35); }
  .pulse-dot { width:7px; height:7px; border-radius:999px; background:var(--green); box-shadow:0 0 8px rgba(16,185,129,.85); }
  .pulse-dot.err { background:var(--red); box-shadow:0 0 8px rgba(239,68,68,.85); }

  .btn {
    display:inline-flex; align-items:center; justify-content:center; gap:6px;
    padding:6px 12px; border-radius:8px; border:1px solid var(--border);
    background:var(--panel-2); color:var(--text-strong); cursor:pointer;
    font-size:12px; font-weight:600; transition:background .15s,border-color .15s,opacity .15s;
    white-space:nowrap;
  }
  .btn:hover { background:#1c2b4a; border-color:#324770; }
  .btn:disabled { opacity:.6; cursor:default; }
  .btn-primary { background:#0284c7; border-color:#0ea5e9; }
  .btn-primary:hover { background:#0369a1; }
  .btn-danger { background:rgba(127,29,29,.65); border-color:#991b1b; color:#fecaca; }
  .btn-danger:hover { background:#991b1b; border-color:#dc2626; }
  .btn-sm { padding:5px 10px; font-size:11.5px; border-radius:7px; }

  /* Tabs */
  .tabs {
    display:flex; align-items:center; gap:4px; overflow-x:auto;
    scrollbar-width:none; -ms-overflow-style:none;
  }
  .tabs::-webkit-scrollbar { display:none; }
  .tab-btn {
    display:inline-flex; align-items:center; gap:8px;
    padding:9px 14px; border:0; background:transparent; color:var(--muted);
    font-size:13px; font-weight:600; cursor:pointer; white-space:nowrap;
    border-bottom:2px solid transparent; transition:color .15s,background .15s,border-color .15s;
    border-radius:8px 8px 0 0;
  }
  .tab-btn:hover { color:var(--text-strong); background:rgba(255,255,255,.03); }
  .tab-btn.active { color:var(--text-strong); border-bottom-color:var(--cyan); background:rgba(56,189,248,.08); }
  .tab-pill {
    padding:1px 7px; border-radius:999px; font-size:11px; font-weight:700;
    background:#1a253b; color:#cbd5e1; font-variant-numeric:tabular-nums;
  }
  .tab-pill.live { background:var(--cyan-soft); color:#7dd3fc; }
  .tab-pill.err { background:var(--red-soft); color:#fca5a5; }
  .tab-panel { display:none; animation:fadeIn .14s ease-out; }
  .tab-panel.active { display:block; }
  @keyframes fadeIn { from { opacity:0; transform:translateY(2px); } to { opacity:1; transform:translateY(0); } }

  /* Cards */
  .card {
    background:var(--panel); border:1px solid var(--border);
    border-radius:var(--radius); padding:16px 18px; margin-bottom:16px;
  }
  .card-head {
    display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center;
    gap:10px; margin-bottom:14px;
  }
  .card-title { margin:0; font-size:15px; font-weight:700; color:var(--text-strong); }
  .card-sub { font-size:12px; color:var(--muted); margin-top:2px; }
  .table-wrap { width:100%; overflow-x:auto; }

  /* 3 Separate Model Scorecards */
  .scorecards {
    display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:14px; margin-bottom:16px;
  }
  @media (max-width:1080px) { .scorecards { grid-template-columns:1fr; } }
  .scorecard {
    position:relative; overflow:hidden;
    background:linear-gradient(180deg,var(--panel) 0%,var(--bg-elev) 100%);
    border:1px solid var(--border); border-radius:var(--radius); padding:16px;
    border-top:3px solid var(--cyan);
  }
  .scorecard.m-combo2 { border-top-color:var(--green); }
  .scorecard.m-runner { border-top-color:var(--violet); }
  .scorecard.m-ctrl_02 { border-top-color:var(--amber); }
  .sc-head { display:flex; justify-content:space-between; align-items:flex-start; gap:10px; margin-bottom:12px; }
  .sc-name { font-size:16px; font-weight:700; color:var(--text-strong); }
  .sc-role { font-size:12px; color:var(--muted); margin-top:2px; }
  .sc-equity-row {
    display:flex; justify-content:space-between; align-items:baseline; gap:10px;
    padding:10px 12px; border-radius:9px; background:rgba(6,9,17,.55); border:1px solid var(--border-soft);
    margin-bottom:12px;
  }
  .sc-eq-label { font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.05em; }
  .sc-eq-val { font-size:22px; font-weight:700; color:var(--text-strong); font-variant-numeric:tabular-nums; }
  .sc-eq-delta { font-size:12px; font-weight:700; font-variant-numeric:tabular-nums; }
  .sc-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; }
  .sc-metric { background:rgba(15,23,42,.42); border:1px solid var(--border-soft); border-radius:8px; padding:8px 10px; }
  .sc-k { font-size:10.5px; color:var(--dim); text-transform:uppercase; letter-spacing:.04em; }
  .sc-val { font-size:14px; font-weight:700; color:var(--text-strong); margin-top:3px; }
  .sc-foot { margin-top:10px; padding-top:9px; border-top:1px solid var(--border-soft); font-size:11.5px; color:var(--muted); display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; }

  /* Model Switcher / Segmented Controls */
  .switcher-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
  .seg-group {
    display:inline-flex; flex-wrap:wrap; gap:3px; padding:3px;
    background:var(--bg-elev); border:1px solid var(--border); border-radius:9px;
  }
  .seg-btn {
    border:0; background:transparent; color:var(--muted); font-size:12px; font-weight:600;
    padding:6px 11px; border-radius:6px; cursor:pointer; transition:background .12s,color .12s;
    white-space:nowrap;
  }
  .seg-btn:hover { color:var(--text-strong); }
  .seg-btn.active { background:var(--panel-2); color:var(--text-strong); box-shadow:inset 0 0 0 1px rgba(56,189,248,.35); }

  /* Model Badges */
  .m-badge {
    display:inline-flex; align-items:center; gap:5px; padding:2px 8px;
    border-radius:999px; font-size:11px; font-weight:700; white-space:nowrap;
  }
  .m-badge-combo2 { background:var(--green-soft); color:#6ee7b7; border:1px solid rgba(16,185,129,.35); }
  .m-badge-runner { background:var(--violet-soft); color:#d8b4fe; border:1px solid rgba(168,85,247,.35); }
  .m-badge-ctrl_02 { background:var(--amber-soft); color:#fcd34d; border:1px solid rgba(245,158,11,.35); }

  /* Chart */
  .chart-shell { position:relative; width:100%; }
  .chart-shell svg { width:100%; height:235px; display:block; overflow:visible; }
  .chart-tooltip {
    position:absolute; pointer-events:none; display:none; z-index:20;
    background:#060911; border:1px solid #334155; border-radius:8px; padding:9px 11px;
    font-size:12px; color:var(--text); box-shadow:0 14px 32px rgba(0,0,0,.6); min-width:195px;
  }

  /* 5s Live Coin Strip */
  .coin-strip { display:grid; grid-template-columns:repeat(auto-fit,minmax(215px,1fr)); gap:12px; }
  .coin-card {
    background:var(--bg-elev); border:1px solid var(--border); border-radius:10px; padding:12px 14px;
    transition:border-color .15s,transform .12s; cursor:pointer;
  }
  .coin-card:hover { border-color:var(--cyan); transform:translateY(-1px); }
  .coin-top { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; }
  .coin-sym { font-weight:700; font-size:14px; color:var(--text-strong); }
  .coin-price-row { display:flex; align-items:baseline; justify-content:space-between; gap:8px; margin-bottom:8px; }
  .coin-price { font-size:19px; font-weight:700; color:var(--text-strong); }
  .coin-delta { font-size:11.5px; font-weight:700; font-variant-numeric:tabular-nums; }
  .coin-meta { display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:11.5px; color:var(--muted); margin-bottom:8px; }
  .coin-models { display:flex; flex-wrap:wrap; gap:4px; }
  .mini-m { font-size:10.5px; padding:1px 6px; border-radius:5px; border:1px solid var(--border); color:var(--dim); }
  .mini-m.on-combo2 { background:var(--green-soft); color:#6ee7b7; border-color:rgba(16,185,129,.4); font-weight:700; }
  .mini-m.on-runner { background:var(--violet-soft); color:#d8b4fe; border-color:rgba(168,85,247,.4); font-weight:700; }
  .mini-m.on-ctrl_02 { background:var(--amber-soft); color:#fcd34d; border-color:rgba(245,158,11,.4); font-weight:700; }

  /* Tables */
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:right; padding:10px 10px; border-bottom:1px solid var(--border-soft); white-space:nowrap; }
  th {
    color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase;
    letter-spacing:.05em; background:rgba(11,17,30,.75);
  }
  th.left, td.left { text-align:left; }
  tbody tr:hover { background:rgba(56,189,248,.05); }
  tr.clickable { cursor:pointer; }
  tr.coin-group-start td { border-top:1px solid var(--border); }

  /* Pills */
  .pill {
    display:inline-flex; align-items:center; gap:5px; padding:2px 8px;
    border-radius:999px; font-size:11px; font-weight:700; letter-spacing:.02em;
  }
  .pill-open { background:var(--blue-soft); color:#93c5fd; border:1px solid rgba(59,130,246,.3); }
  .pill-w { background:var(--green-soft); color:#6ee7b7; border:1px solid rgba(16,185,129,.35); }
  .pill-l { background:var(--red-soft); color:#fca5a5; border:1px solid rgba(239,68,68,.35); }
  .pill-neutral { background:#1a2438; color:#cbd5e1; border:1px solid #2c3b59; }
  .pill-trail { background:var(--violet-soft); color:#d8b4fe; border:1px solid rgba(168,85,247,.35); }
  .pill-warn { background:var(--amber-soft); color:#fcd34d; border:1px solid rgba(245,158,11,.35); }

  /* Deep Dive Specs & Filters */
  .spec-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:10px; margin-bottom:16px; }
  .spec-box { background:var(--bg-elev); border:1px solid var(--border-soft); border-radius:9px; padding:10px 12px; }
  .spec-k { font-size:11px; color:var(--dim); text-transform:uppercase; }
  .spec-v { font-size:14px; font-weight:700; color:var(--text-strong); margin-top:3px; font-variant-numeric:tabular-nums; }

  .toolbar {
    display:flex; flex-wrap:wrap; gap:10px; align-items:flex-end; margin-bottom:12px;
    padding:12px; background:var(--bg-elev); border:1px solid var(--border-soft); border-radius:10px;
  }
  .field { display:flex; flex-direction:column; gap:4px; font-size:11.5px; color:var(--muted); font-weight:600; }
  .field select, .field input {
    background:var(--panel); color:var(--text-strong); border:1px solid var(--border);
    border-radius:8px; padding:7px 10px; font-size:13px; outline:none; min-width:130px;
  }
  .field input[type="search"] { min-width:210px; }
  .field select:focus, .field input:focus { border-color:var(--cyan); }
  .summary-strip {
    display:flex; flex-wrap:wrap; gap:16px; padding:10px 14px; margin-bottom:14px;
    background:var(--bg-elev); border:1px solid var(--border-soft); border-radius:10px;
    font-size:12.5px; font-variant-numeric:tabular-nums;
  }
  .summary-strip span b { color:var(--text-strong); }

  .empty {
    text-align:center; padding:30px 16px; color:var(--muted);
    background:rgba(11,17,30,.55); border:1px dashed var(--border); border-radius:10px;
  }
  .empty-title { font-size:14px; font-weight:600; color:var(--text); margin-bottom:4px; }
  .empty-sub { font-size:12.5px; color:var(--muted); }

  /* System & Alerts */
  .sys-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:14px; margin-bottom:16px; }
  .kv-list { display:flex; flex-direction:column; gap:8px; font-size:13px; }
  .kv-row { display:flex; justify-content:space-between; gap:12px; padding-bottom:7px; border-bottom:1px solid var(--border-soft); }
  .kv-row:last-child { border-bottom:0; padding-bottom:0; }
  .kv-k { color:var(--muted); }
  .kv-v { color:var(--text-strong); font-weight:600; text-align:right; font-variant-numeric:tabular-nums; }
  .events-list { display:flex; flex-direction:column; gap:6px; max-height:520px; overflow-y:auto; }
  .ev-row {
    display:grid; grid-template-columns:165px 68px 92px 1fr; gap:10px; align-items:start;
    padding:8px 10px; border-radius:8px; background:var(--bg-elev); border:1px solid var(--border-soft);
    font-size:12.5px;
  }
  .ev-msg { color:#cbd5e1; word-break:break-word; }

  /* Modal */
  .modal-backdrop {
    position:fixed; inset:0; background:rgba(2,6,23,.76); backdrop-filter:blur(4px);
    display:none; align-items:center; justify-content:center; padding:16px; z-index:60;
  }
  .modal-backdrop.open { display:flex; }
  .modal {
    width:100%; max-width:580px; background:var(--panel); border:1px solid var(--border);
    border-radius:14px; padding:20px; box-shadow:0 25px 70px rgba(0,0,0,.68);
    max-height:90vh; overflow-y:auto;
  }
  .modal-head { display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:14px; }
  .modal-grid { display:grid; grid-template-columns:repeat(2,1fr); gap:10px; }
  .modal-item { background:var(--bg-elev); border:1px solid var(--border-soft); border-radius:8px; padding:10px 12px; }
  .modal-item .k { font-size:11px; color:var(--muted); text-transform:uppercase; }
  .modal-item .v { font-size:14px; font-weight:600; color:var(--text-strong); margin-top:3px; font-variant-numeric:tabular-nums; }

  @media (max-width:720px) {
    .shell { padding:0 12px 28px; }
    .header-sticky { margin:0 -12px 14px; padding:12px 12px 0; }
    .ev-row { grid-template-columns:1fr; gap:4px; }
    .modal-grid { grid-template-columns:1fr; }
  }
</style>
</head>
<body>
<div class="shell">
  <header class="header-sticky">
    <div class="topbar">
      <div class="brand-wrap">
        <span class="brand-mark">NJQUINTIX</span>
        <div class="title-block">
          <h1>3-Model Breakout-Retest Paper Desk</h1>
          <div class="sub" id="metaLine">Connecting to 1H auto-scanner &amp; 5s price feed...</div>
        </div>
      </div>
      <div class="header-controls">
        <span class="badge" id="clockBadge">IST --:--:-- <span class="clock-sep">|</span> UTC --:--:--</span>
        <span class="badge" id="pollBadge">1H Poll: -- <span class="clock-sep">|</span> 5s Tick: --</span>
        <span class="badge __TG_BADGE_CLASS__" id="tgBadge">__TG_BADGE_TEXT__</span>
        <button class="btn btn-primary" id="refreshBtn" onclick="manualRefresh()">Refresh Now</button>
        <form method="POST" action="/logout" style="margin:0;">
          <button class="btn btn-danger" type="submit">Logout</button>
        </form>
      </div>
    </div>

    <div class="status-strip">
      <div class="status-left">
        <span class="sys-chip chip-active"><span id="scannerDot" class="pulse-dot"></span> AUTO PAPER EXECUTION: ACTIVE (1H Setup Scanner)</span>
        <span class="sys-chip chip-paper">PAPER MODE: ACTIVE</span>
        <span class="sys-chip chip-disabled">LIVE ORDERS: DISABLED</span>
      </div>
      <div class="status-right">
        <span id="feedHealthChip" class="sys-chip chip-active">FEED: 1H OK · 5S OK</span>
      </div>
    </div>

    <nav class="tabs" role="tablist" aria-label="Dashboard Sections">
      <button class="tab-btn active" data-tab="dashboard" onclick="switchTab('dashboard')">Dashboard</button>
      <button class="tab-btn" data-tab="models" onclick="switchTab('models')">Models <span class="tab-pill">3</span></button>
      <button class="tab-btn" data-tab="coins" onclick="switchTab('coins')">Coins <span class="tab-pill">6</span></button>
      <button class="tab-btn" data-tab="open-trades" onclick="switchTab('open-trades')">Open Trades <span class="tab-pill" id="tabOpenCount">0</span></button>
      <button class="tab-btn" data-tab="trade-history" onclick="switchTab('trade-history')">Trade History <span class="tab-pill" id="tabClosedCount">0</span></button>
      <button class="tab-btn" data-tab="system" onclick="switchTab('system')">System &amp; Alerts <span class="tab-pill" id="tabEventsCount">0</span></button>
    </nav>
  </header>

  <!-- TAB 1: DASHBOARD -->
  <section id="tab-dashboard" class="tab-panel active">
    <div class="scorecards" id="modelScorecards"></div>

    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Individual Model Equity Curve</h2>
          <div class="card-sub" id="chartSubtitle">Select a model to inspect its standalone equity &amp; cumulative Net R progression</div>
        </div>
        <div class="switcher-row">
          <div class="seg-group" id="chartModelSwitcher">
            <button class="seg-btn active" data-model="combo2" onclick="selectChartModel('combo2')">combo2</button>
            <button class="seg-btn" data-model="runner" onclick="selectChartModel('runner')">diag_trail3.5 + RSI&ge;58</button>
            <button class="seg-btn" data-model="ctrl_02" onclick="selectChartModel('ctrl_02')">ctrl_02</button>
          </div>
          <div class="seg-group">
            <button class="seg-btn active" id="chartModeR" onclick="setChartMode('r')">Net R</button>
            <button class="seg-btn" id="chartModeUsd" onclick="setChartMode('usd')">Equity ($)</button>
          </div>
        </div>
      </div>
      <div id="chartBox"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">5-Second Live Coin Prices &amp; Signal Strip</h2>
          <div class="card-sub">Live mark prices (display-only every 5s), last tick delta, 1H RSI (&ge;58 threshold), and open positions per model</div>
        </div>
        <button class="btn btn-sm" onclick="switchTab('coins')">Per-Coin Breakdown &rarr;</button>
      </div>
      <div class="coin-strip" id="coinStrip"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Active Open Trades Preview</h2>
          <div class="card-sub" id="dashOpenSub">Currently open paper trades clearly tagged by standalone model</div>
        </div>
        <button class="btn btn-sm" onclick="switchTab('open-trades')">Open Trades Tab &rarr;</button>
      </div>
      <div class="table-wrap" id="dashOpenWrap"></div>
    </div>
  </section>

  <!-- TAB 2: MODELS -->
  <section id="tab-models" class="tab-panel">
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">3-Model Standalone Performance Comparison</h2>
          <div class="card-sub">Each model is accounted independently from its own $10,000 baseline (no combined portfolio totals)</div>
        </div>
      </div>
      <div class="table-wrap"><table id="modelCompareTable"></table></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title" id="deepDiveTitle">Model Deep-Dive</h2>
          <div class="card-sub" id="deepDiveSub">Exact rule specification and per-coin breakdown for the selected model</div>
        </div>
        <div class="seg-group" id="modelsTabSwitcher">
          <button class="seg-btn active" data-model="combo2" onclick="selectModelsTabModel('combo2')">combo2</button>
          <button class="seg-btn" data-model="runner" onclick="selectModelsTabModel('runner')">diag_trail3.5 + RSI&ge;58</button>
          <button class="seg-btn" data-model="ctrl_02" onclick="selectModelsTabModel('ctrl_02')">ctrl_02</button>
        </div>
      </div>
      <div class="spec-grid" id="modelSpecGrid"></div>
      <div class="table-wrap"><table id="modelDeepCoinTable"></table></div>
    </div>
  </section>

  <!-- TAB 3: COINS -->
  <section id="tab-coins" class="tab-panel">
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Per-Coin Performance &amp; 5-Second Live Prices</h2>
          <div class="card-sub">Filter by standalone model or inspect all 3 models per coin without cross-model summing</div>
        </div>
        <div class="seg-group" id="coinsModelFilter">
          <button class="seg-btn active" data-model="combo2" onclick="selectCoinsModel('combo2')">combo2</button>
          <button class="seg-btn" data-model="runner" onclick="selectCoinsModel('runner')">diag_trail3.5 + RSI&ge;58</button>
          <button class="seg-btn" data-model="ctrl_02" onclick="selectCoinsModel('ctrl_02')">ctrl_02</button>
          <button class="seg-btn" data-model="ALL" onclick="selectCoinsModel('ALL')">All Models</button>
        </div>
      </div>
      <div class="table-wrap"><table id="coinTable"></table></div>
    </div>
  </section>

  <!-- TAB 4: OPEN TRADES -->
  <section id="tab-open-trades" class="tab-panel">
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Live Open Trades</h2>
          <div class="card-sub">5-second live mark price, entry, initial SL, current trailing SL, TP, unrealized R, fee R, and unrealized PnL ($)</div>
        </div>
        <div class="seg-group" id="openModelPills">
          <button class="seg-btn active" data-model="ALL" onclick="selectOpenModel('ALL')">All Models</button>
          <button class="seg-btn" data-model="combo2" onclick="selectOpenModel('combo2')">combo2</button>
          <button class="seg-btn" data-model="runner" onclick="selectOpenModel('runner')">diag_trail3.5 + RSI&ge;58</button>
          <button class="seg-btn" data-model="ctrl_02" onclick="selectOpenModel('ctrl_02')">ctrl_02</button>
        </div>
      </div>
      <div class="toolbar">
        <div class="field">
          <label for="oCoin">Coin</label>
          <select id="oCoin" onchange="renderOpenTradesTab()">
            <option value="ALL">ALL Coins</option>
            __COINS_OPTS__
          </select>
        </div>
        <button class="btn btn-sm" onclick="resetOpenFilters()">Reset</button>
      </div>
      <div class="summary-strip" id="openSummaryStrip"></div>
      <div class="table-wrap" id="openTradesWrap"></div>
    </div>
  </section>

  <!-- TAB 5: TRADE HISTORY -->
  <section id="tab-trade-history" class="tab-panel">
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Trade History &amp; Execution Log</h2>
          <div class="card-sub">Filter by model, coin, status, or Trade ID; click any row for full execution &amp; alert details</div>
        </div>
      </div>
      <div class="toolbar">
        <div class="field">
          <label for="hStatus">Status</label>
          <select id="hStatus" onchange="renderHistoryTab()">
            <option value="CLOSED" selected>CLOSED</option>
            <option value="ALL">ALL (Open + Closed)</option>
            <option value="OPEN">OPEN Only</option>
          </select>
        </div>
        <div class="field">
          <label for="hModel">Model</label>
          <select id="hModel" onchange="renderHistoryTab()">
            <option value="ALL">ALL Models</option>
            <option value="combo2">combo2 (Primary Core)</option>
            <option value="runner">diag_trail3.5 + RSI&gt;=58</option>
            <option value="ctrl_02">ctrl_02 (Control)</option>
          </select>
        </div>
        <div class="field">
          <label for="hCoin">Coin</label>
          <select id="hCoin" onchange="renderHistoryTab()">
            <option value="ALL">ALL Coins</option>
            __COINS_OPTS__
          </select>
        </div>
        <div class="field">
          <label for="hSort">Sort</label>
          <select id="hSort" onchange="renderHistoryTab()">
            <option value="newest">Newest Entry</option>
            <option value="oldest">Oldest Entry</option>
            <option value="net_desc">Highest Net R</option>
            <option value="net_asc">Lowest Net R</option>
            <option value="dur_desc">Longest Duration</option>
          </select>
        </div>
        <div class="field" style="flex:1;min-width:210px;">
          <label for="hSearch">Search Trade ID / Reason</label>
          <input id="hSearch" type="search" placeholder="Search Trade ID, coin, TP/SL/TRAIL..." oninput="renderHistoryTab()" />
        </div>
        <button class="btn btn-sm" onclick="resetHistoryFilters()">Reset</button>
      </div>
      <div class="summary-strip" id="historySummaryStrip"></div>
      <div class="table-wrap" id="historyTableWrap"></div>
    </div>
  </section>

  <!-- TAB 6: SYSTEM & ALERTS -->
  <section id="tab-system" class="tab-panel">
    <div class="sys-grid" id="systemCards"></div>
    <div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Recent System &amp; Alert Events</h2>
          <div class="card-sub">1H setup scanner lifecycle, auto paper-trade executions, and Telegram alert delivery logs</div>
        </div>
      </div>
      <div class="toolbar">
        <div class="field">
          <label for="eLevel">Level</label>
          <select id="eLevel" onchange="renderEventsTab()">
            <option value="ALL">ALL Levels</option>
            <option value="INFO">INFO</option>
            <option value="WARN">WARN</option>
            <option value="ERROR">ERROR</option>
          </select>
        </div>
        <div class="field">
          <label for="eSource">Source</label>
          <select id="eSource" onchange="renderEventsTab()">
            <option value="ALL">ALL Sources</option>
            <option value="system">system</option>
            <option value="combo2">combo2</option>
            <option value="runner">runner</option>
            <option value="ctrl_02">ctrl_02</option>
          </select>
        </div>
        <div class="field" style="flex:1;min-width:200px;">
          <label for="eSearch">Search Events</label>
          <input id="eSearch" type="search" placeholder="Filter event messages..." oninput="renderEventsTab()" />
        </div>
        <button class="btn btn-sm" onclick="resetEventFilters()">Reset</button>
      </div>
      <div id="eventsBox"></div>
    </div>
  </section>
</div>

<!-- Trade Inspector Modal -->
<div class="modal-backdrop" id="tradeModal" onclick="closeModalOnBackdrop(event)">
  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
    <div class="modal-head">
      <div>
        <div id="modalTitle" style="font-size:16px;font-weight:700;color:#f8fafc;">Trade Details</div>
        <div id="modalSub" class="muted" style="font-size:12px;"></div>
      </div>
      <button class="btn btn-sm" onclick="closeTradeModal()">Close</button>
    </div>
    <div class="modal-grid" id="modalBody"></div>
  </div>
</div>

<script>
const VALID_TABS = ['dashboard', 'models', 'coins', 'open-trades', 'trade-history', 'system'];
const VALID_MODELS = ['combo2', 'runner', 'ctrl_02'];
const POLL_LIVE_MS = __LIVE_POLL_MS__;

let state = {
  activeTab: 'dashboard',
  chartModel: 'combo2',
  chartMode: 'r',
  modelsTabModel: 'combo2',
  coinsModel: 'combo2',
  openModel: 'ALL',
  summary: null,
  trades: [],
  events: [],
};

function esc(v) {
  if (v === null || v === undefined) return '';
  return String(v)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function fmtR(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return (n >= 0 ? '+' : '') + n.toFixed(3) + 'R';
}

function clsR(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '';
  return Number(v) >= 0 ? 'pos' : 'neg';
}

function fmtUsd(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return (n < 0 ? '-$' : '$') + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtPrice(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  const abs = Math.abs(n);
  const d = abs >= 1000 ? 2 : (abs >= 20 ? 3 : 4);
  return n.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}

function fmtDuration(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return '—';
  const s = Math.max(0, Math.floor(Number(sec)));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

function fmtDatePair(iso) {
  if (!iso || iso === 'Never') return iso || '—';
  return iso.replace('T', ' ').replace('Z', ' UTC');
}

function fmtIstShort(iso) {
  if (!iso || iso === 'Never') return '—';
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  const ist = new Date(ms + 19800000);
  const hh = String(ist.getUTCHours()).padStart(2, '0');
  const mm = String(ist.getUTCMinutes()).padStart(2, '0');
  const ss = String(ist.getUTCSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss} IST`;
}

function modelBadge(key, name) {
  const safeKey = VALID_MODELS.includes(key) ? key : 'combo2';
  const label = name || (key === 'runner' ? 'diag_trail3.5 + RSI>=58' : key);
  return `<span class="m-badge m-badge-${safeKey}">${esc(label)}</span>`;
}

function modelColor(key) {
  if (key === 'combo2') return '#10b981';
  if (key === 'runner') return '#a855f7';
  if (key === 'ctrl_02') return '#f59e0b';
  return '#38bdf8';
}

function getInitialTab() {
  const hash = (window.location.hash || '').replace(/^#/, '');
  if (VALID_TABS.includes(hash)) return hash;
  try {
    const saved = localStorage.getItem('njq_active_tab');
    if (saved && VALID_TABS.includes(saved)) return saved;
  } catch (e) {}
  return 'dashboard';
}

function switchTab(tab) {
  if (!VALID_TABS.includes(tab)) tab = 'dashboard';
  state.activeTab = tab;
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === tab);
  });
  document.querySelectorAll('.tab-panel').forEach(panel => {
    panel.classList.toggle('active', panel.id === 'tab-' + tab);
  });
  try { localStorage.setItem('njq_active_tab', tab); } catch (e) {}
  if (window.location.hash !== '#' + tab) history.replaceState(null, '', '#' + tab);
}

function selectChartModel(key) {
  if (!VALID_MODELS.includes(key)) return;
  state.chartModel = key;
  document.querySelectorAll('#chartModelSwitcher .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.model === key);
  });
  renderSelectedModelChart();
}

function setChartMode(mode) {
  state.chartMode = mode === 'usd' ? 'usd' : 'r';
  document.getElementById('chartModeR').classList.toggle('active', state.chartMode === 'r');
  document.getElementById('chartModeUsd').classList.toggle('active', state.chartMode === 'usd');
  renderSelectedModelChart();
}

function selectModelsTabModel(key) {
  if (!VALID_MODELS.includes(key)) return;
  state.modelsTabModel = key;
  document.querySelectorAll('#modelsTabSwitcher .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.model === key);
  });
  if (state.summary) renderModelDeepDive(state.summary);
}

function selectCoinsModel(key) {
  state.coinsModel = key;
  document.querySelectorAll('#coinsModelFilter .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.model === key);
  });
  if (state.summary) renderCoinsTab(state.summary);
}

function selectOpenModel(key) {
  state.openModel = key;
  document.querySelectorAll('#openModelPills .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.model === key);
  });
  renderOpenTradesTab();
}

function updateClock() {
  const nowMs = Date.now();
  const utc = new Date(nowMs);
  const ist = new Date(nowMs + 19800000);
  const fmtDt = d => `${d.getUTCFullYear()}-${String(d.getUTCMonth()+1).padStart(2,'0')}-${String(d.getUTCDate()).padStart(2,'0')} ${String(d.getUTCHours()).padStart(2,'0')}:${String(d.getUTCMinutes()).padStart(2,'0')}:${String(d.getUTCSeconds()).padStart(2,'0')}`;
  const fmtTm = d => `${String(d.getUTCHours()).padStart(2,'0')}:${String(d.getUTCMinutes()).padStart(2,'0')}:${String(d.getUTCSeconds()).padStart(2,'0')}`;

  document.getElementById('clockBadge').innerHTML =
    `IST ${fmtDt(ist)} <span class="clock-sep">|</span> UTC ${fmtTm(utc)}`;

  let barTxt = '1H: --';
  let liveTxt = '5s: --';
  if (state.summary) {
    const lp = state.summary.last_poll_utc;
    if (lp && lp !== 'Never') {
      const ms = Date.parse(lp);
      barTxt = Number.isNaN(ms) ? `1H: ${lp}` : `1H ${Math.max(0, Math.floor((nowMs - ms)/1000))}s ago`;
    } else {
      barTxt = '1H: Pending';
    }
    const lpp = state.summary.live_price_poll_utc;
    if (lpp && lpp !== 'Never') {
      const ms2 = Date.parse(lpp);
      liveTxt = Number.isNaN(ms2) ? `5s: ${lpp}` : `5s ${Math.max(0, Math.floor((nowMs - ms2)/1000))}s ago`;
    } else {
      liveTxt = '5s: Live';
    }
  }
  document.getElementById('pollBadge').innerHTML =
    `${esc(barTxt)} <span class="clock-sep">|</span> ${esc(liveTxt)}`;
}

function renderScorecards(d) {
  document.getElementById('modelScorecards').innerHTML = d.per_model.map(m => {
    const baseCap = Number(m.initial_capital_usd || d.initial_capital_usd || 10000);
    const eq = Number(m.equity_usd ?? (baseCap + m.cum_pnl_usd + (m.unrealized_usd || 0)));
    const eqDelta = eq - baseCap;
    const eqPct = baseCap > 0 ? (eqDelta / baseCap) * 100 : 0;
    const unrR = Number(m.unrealized_r || 0);
    const unrUsd = Number(m.unrealized_usd || 0);
    return `
      <div class="scorecard m-${esc(m.model_key)}">
        <div class="sc-head">
          <div>
            <div class="sc-name">${esc(m.model_name)}</div>
            <div class="sc-role">${esc(m.role)}</div>
          </div>
          ${modelBadge(m.model_key, `${Number(m.risk_weight).toFixed(2)}R Weight`)}
        </div>
        <div class="sc-equity-row">
          <div>
            <div class="sc-eq-label">Standalone Live Equity</div>
            <div class="sc-eq-val">${fmtUsd(eq)}</div>
          </div>
          <div class="sc-eq-delta ${clsR(eqDelta)}" style="text-align:right;">
            <div>${eqDelta >= 0 ? '+' : ''}${eqPct.toFixed(2)}%</div>
            <div class="muted" style="font-size:11px;font-weight:500;">Base ${fmtUsd(baseCap)}</div>
          </div>
        </div>
        <div class="sc-grid">
          <div class="sc-metric">
            <div class="sc-k">Cum Net R</div>
            <div class="sc-val ${clsR(m.cum_net_r)}">${fmtR(m.cum_net_r)}</div>
          </div>
          <div class="sc-metric">
            <div class="sc-k">Unrealized R</div>
            <div class="sc-val ${clsR(unrR)}">${fmtR(unrR)}</div>
          </div>
          <div class="sc-metric">
            <div class="sc-k">Realized PnL</div>
            <div class="sc-val ${clsR(m.cum_pnl_usd)}">${fmtUsd(m.cum_pnl_usd)}</div>
          </div>
          <div class="sc-metric">
            <div class="sc-k">Win Rate</div>
            <div class="sc-val">${m.win_rate_pct.toFixed(1)}% <span class="muted" style="font-size:11px;font-weight:500;">(${m.trades})</span></div>
          </div>
          <div class="sc-metric">
            <div class="sc-k">Open Trades</div>
            <div class="sc-val">${m.open_trades} <span class="muted" style="font-size:11px;font-weight:500;">(${fmtUsd(unrUsd)})</span></div>
          </div>
          <div class="sc-metric">
            <div class="sc-k">Max DD / Streak</div>
            <div class="sc-val">${m.max_drawdown_r.toFixed(2)}R / ${m.longest_losing_streak}</div>
          </div>
        </div>
        <div class="sc-foot">
          <span>${esc(m.trail_rule)}</span>
          <span>T/30d: <b>${m.trades_per_30d.toFixed(1)}</b></span>
        </div>
      </div>`;
  }).join('');
}

function renderSelectedModelChart() {
  const box = document.getElementById('chartBox');
  if (!state.summary) return;
  const m = state.summary.per_model.find(x => x.model_key === state.chartModel) || state.summary.per_model[0];
  if (!m) return;
  const curve = m.equity_curve || [];
  const baseCap = Number(m.initial_capital_usd || state.summary.initial_capital_usd || 10000);
  document.getElementById('chartSubtitle').textContent =
    `${m.model_name} (${m.role} · ${Number(m.risk_weight).toFixed(2)}R) standalone progression from ${fmtUsd(baseCap)}`;

  if (curve.length < 2) {
    box.innerHTML = `
      <div class="empty">
        <div class="empty-title">Waiting for ${esc(m.model_name)}'s first closed trade</div>
        <div class="empty-sub">Standalone baseline ${esc(fmtUsd(baseCap))} · Currently ${m.open_trades} open trade(s). Chart plots automatically on first closed trade.</div>
      </div>`;
    return;
  }

  const isUsd = state.chartMode === 'usd';
  const vals = curve.map(p => isUsd ? Number(p.equity_usd) : Number(p.cum_net_r));
  const baseLine = isUsd ? baseCap : 0;
  const w = 1000, h = 230, padL = 64, padR = 20, padT = 22, padB = 28;
  let minV = Math.min(baseLine, ...vals);
  let maxV = Math.max(baseLine, ...vals);
  if (Math.abs(maxV - minV) < 1e-6) {
    minV -= isUsd ? 100 : 0.5;
    maxV += isUsd ? 100 : 0.5;
  } else {
    const margin = (maxV - minV) * 0.1;
    minV -= margin;
    maxV += margin;
  }
  const span = (maxV - minV) || 1;
  const xAt = i => padL + (i / (curve.length - 1)) * (w - padL - padR);
  const yAt = v => h - padB - ((v - minV) / span) * (h - padT - padB);
  const coords = curve.map((p, i) => ({ x: xAt(i), y: yAt(vals[i]), p, v: vals[i] }));
  const linePts = coords.map(c => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
  const areaPts = `${coords[0].x.toFixed(1)},${(h - padB).toFixed(1)} ${linePts} ${coords[coords.length - 1].x.toFixed(1)},${(h - padB).toFixed(1)}`;
  const zeroY = yAt(baseLine);

  let gridHtml = '';
  for (let t = 0; t <= 4; t++) {
    const val = minV + (span * t) / 4;
    const y = yAt(val);
    const lbl = isUsd ? fmtUsd(val) : fmtR(val);
    gridHtml += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#152036" stroke-width="1"/>`;
    gridHtml += `<text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="11">${esc(lbl)}</text>`;
  }

  const lastVal = vals[vals.length - 1];
  const strokeColor = lastVal >= baseLine ? modelColor(m.model_key) : '#ef4444';
  const fillColor = lastVal >= baseLine ? `${strokeColor}26` : 'rgba(239,68,68,0.14)';
  const dotsHtml = coords.map((c, idx) =>
    `<circle class="pt-dot" data-idx="${idx}" cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="4" fill="${strokeColor}" stroke="#060911" stroke-width="1.5" style="cursor:pointer;"/>`
  ).join('');

  box.innerHTML = `
    <div class="chart-shell">
      <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
        ${gridHtml}
        <line x1="${padL}" y1="${zeroY.toFixed(1)}" x2="${w - padR}" y2="${zeroY.toFixed(1)}" stroke="#334155" stroke-dasharray="4 4"/>
        <polygon points="${areaPts}" fill="${fillColor}" />
        <polyline fill="none" stroke="${strokeColor}" stroke-width="2.5" stroke-linejoin="round" points="${linePts}"/>
        ${dotsHtml}
        <text x="${padL}" y="14" fill="#94a3b8" font-size="11">
          ${esc(m.model_name)} · Peak: ${esc(isUsd ? fmtUsd(Math.max(...vals)) : fmtR(Math.max(...vals)))} | Low: ${esc(isUsd ? fmtUsd(Math.min(...vals)) : fmtR(Math.min(...vals)))} | Current: ${esc(isUsd ? fmtUsd(lastVal) : fmtR(lastVal))} (${curve.length - 1} closed)
        </text>
      </svg>
      <div class="chart-tooltip" id="chartTooltip"></div>
    </div>`;

  const tip = document.getElementById('chartTooltip');
  const shell = box.querySelector('.chart-shell');
  box.querySelectorAll('.pt-dot').forEach(dot => {
    dot.addEventListener('mouseenter', ev => {
      const pt = curve[Number(dot.dataset.idx)];
      if (!pt) return;
      tip.innerHTML = `
        <div style="font-weight:700;color:#f8fafc;margin-bottom:3px;">${esc(pt.trade_uid || pt.label)}</div>
        <div class="muted" style="font-size:11px;margin-bottom:6px;">${esc(fmtDatePair(pt.label))}</div>
        ${pt.coin ? `<div>Coin: <b>${esc(pt.coin)}</b> · Trade ${fmtR(pt.net_r)}</div>` : ''}
        <div>Cum Net R: <b class="${clsR(pt.cum_net_r)}">${fmtR(pt.cum_net_r)}</b></div>
        <div>Equity: <b>${fmtUsd(pt.equity_usd)}</b></div>
      `;
      tip.style.display = 'block';
      const rect = shell.getBoundingClientRect();
      tip.style.left = Math.min(rect.width - 210, Math.max(8, ev.clientX - rect.left + 12)) + 'px';
      tip.style.top = Math.max(8, ev.clientY - rect.top - 72) + 'px';
    });
    dot.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  });
}

function coinDeltaHtml(markPrice, prevPrice) {
  if (markPrice === null || markPrice === undefined) return '<span class="coin-delta muted">—</span>';
  const cur = Number(markPrice);
  const prev = (prevPrice !== null && prevPrice !== undefined) ? Number(prevPrice) : cur;
  const diff = cur - prev;
  const pct = prev > 0 ? (diff / prev) * 100 : 0;
  if (Math.abs(diff) < 1e-12) {
    return '<span class="coin-delta muted">• 0.00%</span>';
  }
  const arrow = diff > 0 ? '▲' : '▼';
  const cls = diff > 0 ? 'pos' : 'neg';
  return `<span class="coin-delta ${cls}">${arrow} ${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</span>`;
}

function renderCoinStrip(d) {
  const openByCoinModel = {};
  for (const t of state.trades) {
    if (t.status !== 'OPEN') continue;
    openByCoinModel[t.coin] = openByCoinModel[t.coin] || {};
    openByCoinModel[t.coin][t.model_key] = (openByCoinModel[t.coin][t.model_key] || 0) + 1;
  }

  document.getElementById('coinStrip').innerHTML = d.per_coin.map(c => {
    const rsi = c.rsi_1h !== null && c.rsi_1h !== undefined ? Number(c.rsi_1h) : null;
    const rsiCls = rsi === null ? 'pill-neutral' : (rsi >= 58 ? 'pill-w' : 'pill-neutral');
    const mpMap = openByCoinModel[c.coin] || {};
    const c2 = mpMap.combo2 || 0;
    const rn = mpMap.runner || 0;
    const ct = mpMap.ctrl_02 || 0;
    return `
      <div class="coin-card" onclick="switchTab('coins')" title="Click to open Per-Coin Breakdown">
        <div class="coin-top">
          <span class="coin-sym">${esc(c.coin)}</span>
          <span class="pill ${c.open_trades > 0 ? 'pill-open' : 'pill-neutral'}">${c.open_trades} open</span>
        </div>
        <div class="coin-price-row">
          <span class="coin-price">${fmtPrice(c.mark_price)}</span>
          ${coinDeltaHtml(c.mark_price, c.prev_mark_price)}
        </div>
        <div class="coin-meta">
          <span class="pill ${rsiCls}">RSI ${rsi !== null ? rsi.toFixed(1) : '—'}</span>
          <span title="${esc(c.snapshot_updated_utc || '')}">Tick ${esc(fmtIstShort(c.snapshot_updated_utc))}</span>
        </div>
        <div class="coin-models">
          <span class="mini-m ${c2 ? 'on-combo2' : ''}">c2:${c2}</span>
          <span class="mini-m ${rn ? 'on-runner' : ''}">run:${rn}</span>
          <span class="mini-m ${ct ? 'on-ctrl_02' : ''}">ctrl:${ct}</span>
        </div>
      </div>`;
  }).join('');
}

function renderDashboardOpenSummary(trades) {
  const open = trades.filter(t => t.status === 'OPEN');
  const wrap = document.getElementById('dashOpenWrap');
  document.getElementById('dashOpenSub').textContent = open.length
    ? `${open.length} active position(s) updating live every 5s`
    : 'No active positions open — 1H setup scanner active across 6 coins × 3 models';

  if (!open.length) {
    wrap.innerHTML = `
      <div class="empty">
        <div class="empty-title">No open trades right now</div>
        <div class="empty-sub">When a closed 1H candle triggers a valid breakout-retest setup, the matching model(s) open paper positions automatically.</div>
      </div>`;
    return;
  }

  const rows = open.slice(0, 9).map(r => {
    const pnl = r.unrealized_pnl_usd !== undefined ? r.unrealized_pnl_usd : (r.unrealized_r * r.risk_usd);
    const trail = r.trail_active
      ? '<span class="pill pill-trail">TRAIL ACTIVE</span>'
      : '<span class="pill pill-neutral">INITIAL SL</span>';
    return `<tr class="clickable" onclick="openTradeModal('${esc(r.trade_uid)}')">
      <td class="left mono">${esc(r.trade_uid)}</td>
      <td class="left">${modelBadge(r.model_key, r.model_name)}</td>
      <td class="left"><b>${esc(r.coin)}</b></td>
      <td class="num">${fmtPrice(r.entry_price)}</td>
      <td class="num">${fmtPrice(r.current_sl)}</td>
      <td class="num">${fmtPrice(r.tp_price)}</td>
      <td class="num"><b>${fmtPrice(r.mark_price)}</b></td>
      <td class="num ${clsR(r.unrealized_r)}">${fmtR(r.unrealized_r)}</td>
      <td class="num ${clsR(pnl)}">${fmtUsd(pnl)}</td>
      <td>${trail}</td>
      <td class="num">${fmtDuration(r.duration_seconds)}</td>
    </tr>`;
  }).join('');

  wrap.innerHTML = `<table>
    <thead><tr>
      <th class="left">Trade ID</th><th class="left">Model</th><th class="left">Coin</th>
      <th>Entry</th><th>Cur SL</th><th>TP</th><th>5s Mark</th>
      <th>Unr R</th><th>Unr PnL</th><th>Trail</th><th>Duration</th>
    </tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderModelsTab(d) {
  const head = `<thead><tr>
    <th class="left">Model</th><th class="left">Role</th><th>Weight</th><th>Baseline</th><th>Live Equity</th>
    <th>Open</th><th>Closed</th><th>T/30d</th><th>Win Rate</th><th>Avg Gross R</th><th>Avg Fee R</th>
    <th>Avg Net R</th><th>Cum Net R</th><th>PnL ($)</th><th>Max DD</th><th>Max Streak</th>
  </tr></thead>`;

  const rows = d.per_model.map(m => {
    const eq = Number(m.equity_usd ?? (d.initial_capital_usd + m.cum_pnl_usd + (m.unrealized_usd || 0)));
    return `<tr class="clickable" onclick="selectModelsTabModel('${esc(m.model_key)}')">
      <td class="left">${modelBadge(m.model_key, m.model_name)}</td>
      <td class="left">${esc(m.role)}</td>
      <td class="num">${Number(m.risk_weight).toFixed(2)}R</td>
      <td class="num">${fmtUsd(m.initial_capital_usd || d.initial_capital_usd)}</td>
      <td class="num ${clsR(eq - (m.initial_capital_usd || d.initial_capital_usd))}"><b>${fmtUsd(eq)}</b></td>
      <td class="num">${m.open_trades}</td>
      <td class="num">${m.trades}</td>
      <td class="num">${m.trades_per_30d.toFixed(2)}</td>
      <td class="num">${m.win_rate_pct.toFixed(2)}%</td>
      <td class="num">${fmtR(m.avg_gross_r)}</td>
      <td class="num">-${m.avg_fee_r.toFixed(3)}R</td>
      <td class="num ${clsR(m.avg_net_r)}">${fmtR(m.avg_net_r)}</td>
      <td class="num ${clsR(m.cum_net_r)}"><b>${fmtR(m.cum_net_r)}</b></td>
      <td class="num ${clsR(m.cum_pnl_usd)}">${fmtUsd(m.cum_pnl_usd)}</td>
      <td class="num">${m.max_drawdown_r.toFixed(2)}R</td>
      <td class="num">${m.longest_losing_streak}</td>
    </tr>`;
  }).join('');

  document.getElementById('modelCompareTable').innerHTML = head + `<tbody>${rows}</tbody>`;
  renderModelDeepDive(d);
}

function renderModelDeepDive(d) {
  const m = d.per_model.find(x => x.model_key === state.modelsTabModel) || d.per_model[0];
  if (!m) return;
  const rd = m.rule_details || {};
  document.getElementById('deepDiveTitle').innerHTML = `${modelBadge(m.model_key, m.model_name)} &nbsp;Standalone Spec &amp; Per-Coin Breakdown`;
  document.getElementById('deepDiveSub').textContent = `${m.role} · ${m.trail_rule}`;

  const rsiTxt = rd.min_rsi_1h > 0 ? `>= ${Number(rd.min_rsi_1h).toFixed(0)}` : 'No RSI Filter';
  const specs = [
    ['Direction', rd.allow_short ? 'LONG / SHORT' : 'LONG-Only'],
    ['Risk Weight', `${Number(m.risk_weight).toFixed(2)}R`],
    ['Take Profit', `${Number(rd.tp_r || 8).toFixed(1)}R`],
    ['ATR Trail', `${Number(rd.trail_atr_mult || 0).toFixed(2)}*ATR @ +${Number(rd.trail_activate_r || 0).toFixed(1)}R`],
    ['1H RSI Filter', rsiTxt],
    ['1H ADX / EMA50', `ADX >= ${Number(rd.min_adx_1h || 15).toFixed(0)} · EMA50 ${rd.require_ema50_1h ? 'ON' : 'OFF'}`],
    ['Limits', `Max ${rd.max_trades_per_day || 2}/day · ${rd.cooldown_bars || 2}b cooldown`],
    ['Standalone Equity', fmtUsd(m.equity_usd)],
  ];
  document.getElementById('modelSpecGrid').innerHTML = specs.map(([k, v]) => `
    <div class="spec-box">
      <div class="spec-k">${esc(k)}</div>
      <div class="spec-v">${esc(v)}</div>
    </div>`).join('');

  const head = `<thead><tr>
    <th class="left">Coin</th><th>5s Mark</th><th>RSI_1H</th><th>Open</th><th>Closed</th>
    <th>T/30d</th><th>Win Rate</th><th>Avg Gross R</th><th>Avg Fee R</th>
    <th>Avg Net R</th><th>Cum Net R</th><th>PnL ($)</th><th>Max DD</th><th>Max Streak</th>
  </tr></thead>`;

  const rows = (m.per_coin || []).map(c => {
    const rsi = c.rsi_1h !== null && c.rsi_1h !== undefined ? Number(c.rsi_1h) : null;
    const rsiBadge = rsi === null ? '<span class="muted">—</span>'
      : `<span class="pill ${rsi >= 58 ? 'pill-w' : 'pill-neutral'}">${rsi.toFixed(2)}</span>`;
    return `<tr>
      <td class="left"><b>${esc(c.coin)}</b></td>
      <td class="num">${fmtPrice(c.mark_price)}</td>
      <td class="num">${rsiBadge}</td>
      <td class="num">${c.open_trades}</td>
      <td class="num">${c.trades}</td>
      <td class="num">${c.trades_per_30d.toFixed(2)}</td>
      <td class="num">${c.win_rate_pct.toFixed(2)}%</td>
      <td class="num">${fmtR(c.avg_gross_r)}</td>
      <td class="num">-${c.avg_fee_r.toFixed(3)}R</td>
      <td class="num ${clsR(c.avg_net_r)}">${fmtR(c.avg_net_r)}</td>
      <td class="num ${clsR(c.cum_net_r)}">${fmtR(c.cum_net_r)}</td>
      <td class="num ${clsR(c.cum_pnl_usd)}">${fmtUsd(c.cum_pnl_usd)}</td>
      <td class="num">${c.max_drawdown_r.toFixed(2)}R</td>
      <td class="num">${c.longest_losing_streak}</td>
    </tr>`;
  }).join('');

  document.getElementById('modelDeepCoinTable').innerHTML = head + `<tbody>${rows}</tbody>`;
}

function renderCoinsTab(d) {
  const showAll = state.coinsModel === 'ALL';
  const head = `<thead><tr>
    <th class="left">Coin</th>${showAll ? '<th class="left">Model</th>' : ''}<th>5s Mark Price</th><th>Tick Delta</th><th>RSI_1H</th>
    <th>Last 1H Bar</th><th>Open</th><th>Closed</th><th>T/30d</th><th>Win Rate</th>
    <th>Avg Gross R</th><th>Avg Fee R</th><th>Avg Net R</th><th>Cum Net R</th>
    <th>PnL ($)</th><th>Max DD</th><th>Max Streak</th>
  </tr></thead>`;

  let bodyRows = '';
  if (!showAll) {
    const m = d.per_model.find(x => x.model_key === state.coinsModel) || d.per_model[0];
    const list = (m && m.per_coin) ? m.per_coin : d.per_coin;
    bodyRows = list.map(c => {
      const rsi = c.rsi_1h !== null && c.rsi_1h !== undefined ? Number(c.rsi_1h) : null;
      const rsiBadge = rsi === null ? '<span class="muted">—</span>'
        : `<span class="pill ${rsi >= 58 ? 'pill-w' : 'pill-neutral'}">${rsi.toFixed(2)}</span>`;
      return `<tr>
        <td class="left"><b>${esc(c.coin)}</b></td>
        <td class="num"><b>${fmtPrice(c.mark_price)}</b></td>
        <td class="num">${coinDeltaHtml(c.mark_price, c.prev_mark_price)}</td>
        <td class="num">${rsiBadge}</td>
        <td class="num muted">${esc(fmtDatePair(c.last_bar_time))}</td>
        <td class="num">${c.open_trades}</td>
        <td class="num">${c.trades}</td>
        <td class="num">${c.trades_per_30d.toFixed(2)}</td>
        <td class="num">${c.win_rate_pct.toFixed(2)}%</td>
        <td class="num">${fmtR(c.avg_gross_r)}</td>
        <td class="num">-${c.avg_fee_r.toFixed(3)}R</td>
        <td class="num ${clsR(c.avg_net_r)}">${fmtR(c.avg_net_r)}</td>
        <td class="num ${clsR(c.cum_net_r)}">${fmtR(c.cum_net_r)}</td>
        <td class="num ${clsR(c.cum_pnl_usd)}">${fmtUsd(c.cum_pnl_usd)}</td>
        <td class="num">${c.max_drawdown_r.toFixed(2)}R</td>
        <td class="num">${c.longest_losing_streak}</td>
      </tr>`;
    }).join('');
  } else {
    const coins = d.per_coin.map(c => c.coin);
    for (const coin of coins) {
      d.per_model.forEach((m, idx) => {
        const c = (m.per_coin || []).find(x => x.coin === coin);
        if (!c) return;
        const rsi = c.rsi_1h !== null && c.rsi_1h !== undefined ? Number(c.rsi_1h) : null;
        const rsiBadge = rsi === null ? '<span class="muted">—</span>'
          : `<span class="pill ${rsi >= 58 ? 'pill-w' : 'pill-neutral'}">${rsi.toFixed(2)}</span>`;
        bodyRows += `<tr class="${idx === 0 ? 'coin-group-start' : ''}">
          <td class="left">${idx === 0 ? `<b>${esc(coin)}</b>` : '<span class="muted">↳</span>'}</td>
          <td class="left">${modelBadge(m.model_key, m.model_name)}</td>
          <td class="num">${idx === 0 ? `<b>${fmtPrice(c.mark_price)}</b>` : '<span class="muted">—</span>'}</td>
          <td class="num">${idx === 0 ? coinDeltaHtml(c.mark_price, c.prev_mark_price) : '<span class="muted">—</span>'}</td>
          <td class="num">${idx === 0 ? rsiBadge : '<span class="muted">—</span>'}</td>
          <td class="num muted">${idx === 0 ? esc(fmtDatePair(c.last_bar_time)) : '—'}</td>
          <td class="num">${c.open_trades}</td>
          <td class="num">${c.trades}</td>
          <td class="num">${c.trades_per_30d.toFixed(2)}</td>
          <td class="num">${c.win_rate_pct.toFixed(2)}%</td>
          <td class="num">${fmtR(c.avg_gross_r)}</td>
          <td class="num">-${c.avg_fee_r.toFixed(3)}R</td>
          <td class="num ${clsR(c.avg_net_r)}">${fmtR(c.avg_net_r)}</td>
          <td class="num ${clsR(c.cum_net_r)}">${fmtR(c.cum_net_r)}</td>
          <td class="num ${clsR(c.cum_pnl_usd)}">${fmtUsd(c.cum_pnl_usd)}</td>
          <td class="num">${c.max_drawdown_r.toFixed(2)}R</td>
          <td class="num">${c.longest_losing_streak}</td>
        </tr>`;
      });
    }
  }

  document.getElementById('coinTable').innerHTML = head + `<tbody>${bodyRows}</tbody>`;
}

function resetOpenFilters() {
  selectOpenModel('ALL');
  document.getElementById('oCoin').value = 'ALL';
  renderOpenTradesTab();
}

function renderOpenTradesTab() {
  const fModel = state.openModel;
  const fCoin = document.getElementById('oCoin').value;
  const open = state.trades.filter(t => t.status === 'OPEN'
    && (fModel === 'ALL' || t.model_key === fModel)
    && (fCoin === 'ALL' || t.coin === fCoin));

  if (fModel === 'ALL') {
    const c2 = open.filter(t => t.model_key === 'combo2').length;
    const rn = open.filter(t => t.model_key === 'runner').length;
    const ct = open.filter(t => t.model_key === 'ctrl_02').length;
    document.getElementById('openSummaryStrip').innerHTML = `
      <span>Total Open Trades: <b>${open.length}</b></span>
      <span>combo2: <b>${c2}</b></span>
      <span>diag_trail3.5 + RSI&ge;58: <b>${rn}</b></span>
      <span>ctrl_02: <b>${ct}</b></span>
      <span class="muted">Select an individual model pill for standalone risk/PnL totals.</span>
    `;
  } else {
    const totRisk = open.reduce((a, t) => a + Number(t.risk_usd || 0), 0);
    const totNotional = open.reduce((a, t) => a + Number(t.notional_usd || 0), 0);
    const totUnrR = open.reduce((a, t) => a + Number(t.unrealized_r || 0), 0);
    const totUnrUsd = open.reduce((a, t) => a + Number(t.unrealized_pnl_usd ?? (t.unrealized_r * t.risk_usd) ?? 0), 0);
    const avgEstFee = open.length ? open.reduce((a, t) => a + Number(t.est_fee_r || 0), 0) / open.length : 0;
    document.getElementById('openSummaryStrip').innerHTML = `
      <span>Open (${esc(fModel)}): <b>${open.length}</b></span>
      <span>Risk: <b>${fmtUsd(totRisk)}</b></span>
      <span>Notional: <b>${fmtUsd(totNotional)}</b></span>
      <span>Unrealized R: <b class="${clsR(totUnrR)}">${fmtR(totUnrR)}</b></span>
      <span>Avg Est. Fee R: <b>-${avgEstFee.toFixed(3)}R</b></span>
      <span>Unrealized PnL: <b class="${clsR(totUnrUsd)}">${fmtUsd(totUnrUsd)}</b></span>
    `;
  }

  const wrap = document.getElementById('openTradesWrap');
  if (!open.length) {
    wrap.innerHTML = `
      <div class="empty">
        <div class="empty-title">No open trades match the current filter</div>
        <div class="empty-sub">When a closed 1H bar triggers a valid breakout-retest setup, the paper position opens automatically here.</div>
      </div>`;
    return;
  }

  const head = `<thead><tr>
    <th class="left">Trade ID</th><th class="left">Model</th><th class="left">Coin</th><th>Side</th>
    <th class="left">Entry Time</th><th>Entry Price</th><th>Initial SL</th><th>Current SL</th><th>TP</th>
    <th>5s Live Mark</th><th>Weight</th><th>Unrealized R</th><th>Fee R</th><th>Unrealized PnL</th>
    <th>Trail State</th><th>Duration</th>
  </tr></thead>`;

  const rows = open.map(r => {
    const pnl = r.unrealized_pnl_usd !== undefined ? r.unrealized_pnl_usd : (r.unrealized_r * r.risk_usd);
    const fee = r.est_fee_r !== undefined && r.est_fee_r !== null ? `~-${Number(r.est_fee_r).toFixed(3)}R` : '—';
    const trail = r.trail_active
      ? `<span class="pill pill-trail">TRAIL ACTIVE</span><br><span class="muted" style="font-size:11px;">Peak ${fmtPrice(r.peak_price)}</span>`
      : `<span class="pill pill-neutral">INITIAL SL</span><br><span class="muted" style="font-size:11px;">Peak ${fmtPrice(r.peak_price)}</span>`;
    return `<tr class="clickable" onclick="openTradeModal('${esc(r.trade_uid)}')">
      <td class="left mono">${esc(r.trade_uid)}</td>
      <td class="left">${modelBadge(r.model_key, r.model_name)}</td>
      <td class="left"><b>${esc(r.coin)}</b></td>
      <td><span class="pill pill-w">${esc(r.side)}</span></td>
      <td class="left muted">${esc(fmtDatePair(r.entry_time))}</td>
      <td class="num">${fmtPrice(r.entry_price)}</td>
      <td class="num">${fmtPrice(r.initial_sl)}</td>
      <td class="num">${fmtPrice(r.current_sl)}</td>
      <td class="num">${fmtPrice(r.tp_price)}</td>
      <td class="num"><b>${fmtPrice(r.mark_price)}</b></td>
      <td class="num">${Number(r.risk_weight).toFixed(2)}R</td>
      <td class="num ${clsR(r.unrealized_r)}">${fmtR(r.unrealized_r)}</td>
      <td class="num muted">${fee}</td>
      <td class="num ${clsR(pnl)}">${fmtUsd(pnl)}</td>
      <td>${trail}</td>
      <td class="num">${fmtDuration(r.duration_seconds)}</td>
    </tr>`;
  }).join('');

  wrap.innerHTML = `<table>${head}<tbody>${rows}</tbody></table>`;
}

function resetHistoryFilters() {
  document.getElementById('hStatus').value = 'CLOSED';
  document.getElementById('hModel').value = 'ALL';
  document.getElementById('hCoin').value = 'ALL';
  document.getElementById('hSort').value = 'newest';
  document.getElementById('hSearch').value = '';
  renderHistoryTab();
}

function renderHistoryTab() {
  const status = document.getElementById('hStatus').value;
  const model = document.getElementById('hModel').value;
  const coin = document.getElementById('hCoin').value;
  const sort = document.getElementById('hSort').value;
  const q = document.getElementById('hSearch').value.trim().toLowerCase();

  let list = state.trades.filter(t => {
    if (status !== 'ALL' && t.status !== status) return false;
    if (model !== 'ALL' && t.model_key !== model) return false;
    if (coin !== 'ALL' && t.coin !== coin) return false;
    if (q) {
      const hay = `${t.trade_uid} ${t.model_name} ${t.coin} ${t.exit_reason || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  list = list.slice().sort((a, b) => {
    if (sort === 'oldest') return (a.entry_ts_ms || 0) - (b.entry_ts_ms || 0);
    if (sort === 'net_desc') {
      const av = a.status === 'OPEN' ? Number(a.unrealized_r || 0) : Number(a.net_r || 0);
      const bv = b.status === 'OPEN' ? Number(b.unrealized_r || 0) : Number(b.net_r || 0);
      return bv - av;
    }
    if (sort === 'net_asc') {
      const av = a.status === 'OPEN' ? Number(a.unrealized_r || 0) : Number(a.net_r || 0);
      const bv = b.status === 'OPEN' ? Number(b.unrealized_r || 0) : Number(b.net_r || 0);
      return av - bv;
    }
    if (sort === 'dur_desc') return Number(b.duration_seconds || 0) - Number(a.duration_seconds || 0);
    return (b.entry_ts_ms || 0) - (a.entry_ts_ms || 0);
  });

  const closedOnly = list.filter(t => t.status === 'CLOSED');
  if (model === 'ALL') {
    const c2 = closedOnly.filter(t => t.model_key === 'combo2').length;
    const rn = closedOnly.filter(t => t.model_key === 'runner').length;
    const ct = closedOnly.filter(t => t.model_key === 'ctrl_02').length;
    document.getElementById('historySummaryStrip').innerHTML = `
      <span>Matching Rows: <b>${list.length}</b></span>
      <span>Closed — combo2: <b>${c2}</b> | runner: <b>${rn}</b> | ctrl_02: <b>${ct}</b></span>
      <span class="muted">Select an individual model to inspect standalone filtered Net R &amp; PnL totals.</span>
    `;
  } else {
    const wins = closedOnly.filter(t => t.outcome === 'W').length;
    const wr = closedOnly.length ? (wins / closedOnly.length) * 100 : 0;
    const sumNetR = closedOnly.reduce((a, t) => a + Number(t.net_r || 0), 0);
    const sumFeeR = closedOnly.reduce((a, t) => a + Number(t.fee_r || 0), 0);
    const sumPnl = closedOnly.reduce((a, t) => a + Number(t.pnl_usd || 0), 0);
    document.getElementById('historySummaryStrip').innerHTML = `
      <span>Showing: <b>${list.length}</b> trade(s)</span>
      <span>Closed Win Rate: <b>${wr.toFixed(1)}%</b> (${wins}W / ${closedOnly.length - wins}L)</span>
      <span>Closed Net R: <b class="${clsR(sumNetR)}">${fmtR(sumNetR)}</b></span>
      <span>Closed Fee R: <b>-${sumFeeR.toFixed(3)}R</b></span>
      <span>Realized PnL: <b class="${clsR(sumPnl)}">${fmtUsd(sumPnl)}</b></span>
    `;
  }

  const wrap = document.getElementById('historyTableWrap');
  if (!list.length) {
    wrap.innerHTML = `
      <div class="empty">
        <div class="empty-title">No trades match these history filters</div>
        <div class="empty-sub">Closed paper trades will appear here with entry/exit price, exit reason (TP/SL/TRAIL), gross R, fee R, net R, and realized PnL ($).</div>
      </div>`;
    return;
  }

  const head = `<thead><tr>
    <th class="left">Trade ID</th><th class="left">Model</th><th class="left">Coin</th><th>Status</th>
    <th class="left">Entry Time</th><th class="left">Exit Time</th><th>Entry Price</th><th>Exit / Mark</th>
    <th>Exit Reason</th><th>Gross R</th><th>Fee R</th><th>Net R</th><th>Realized PnL</th><th>Duration</th>
  </tr></thead>`;

  const rows = list.map(r => {
    const isOpen = r.status === 'OPEN';
    const badge = isOpen
      ? '<span class="pill pill-open">OPEN</span>'
      : (r.outcome === 'W' ? '<span class="pill pill-w">WIN</span>' : '<span class="pill pill-l">LOSS</span>');
    const reason = isOpen
      ? (r.trail_active ? '<span class="pill pill-trail">OPEN · TRAIL</span>' : '<span class="pill pill-neutral">OPEN · INIT SL</span>')
      : `<span class="pill ${r.exit_reason === 'TP' ? 'pill-w' : (r.exit_reason === 'TRAIL' ? 'pill-trail' : 'pill-l')}">${esc(r.exit_reason || '—')}</span>`;
    const priceOut = isOpen ? r.mark_price : r.exit_price;
    const grossR = isOpen ? r.unrealized_r : r.gross_r;
    const feeTxt = isOpen
      ? (r.est_fee_r !== undefined ? `~-${Number(r.est_fee_r).toFixed(3)}R` : '—')
      : `-${Number(r.fee_r).toFixed(3)}R`;
    const netR = isOpen ? r.unrealized_r : r.net_r;
    const pnl = isOpen ? (r.unrealized_pnl_usd ?? (r.unrealized_r * r.risk_usd)) : r.pnl_usd;
    return `<tr class="clickable" onclick="openTradeModal('${esc(r.trade_uid)}')">
      <td class="left mono">${esc(r.trade_uid)}</td>
      <td class="left">${modelBadge(r.model_key, r.model_name)}</td>
      <td class="left"><b>${esc(r.coin)}</b></td>
      <td>${badge}</td>
      <td class="left muted">${esc(fmtDatePair(r.entry_time))}</td>
      <td class="left muted">${esc(fmtDatePair(r.exit_time))}</td>
      <td class="num">${fmtPrice(r.entry_price)}</td>
      <td class="num">${fmtPrice(priceOut)}</td>
      <td>${reason}</td>
      <td class="num ${clsR(grossR)}">${fmtR(grossR)}</td>
      <td class="num muted">${feeTxt}</td>
      <td class="num ${clsR(netR)}"><b>${fmtR(netR)}</b></td>
      <td class="num ${clsR(pnl)}">${fmtUsd(pnl)}</td>
      <td class="num">${fmtDuration(r.duration_seconds)}</td>
    </tr>`;
  }).join('');

  wrap.innerHTML = `<table>${head}<tbody>${rows}</tbody></table>`;
}

function renderSystemCards(d) {
  const sys = d.system || {};
  const errPill = d.last_error ? '<span class="pill pill-l">ERROR</span>' : '<span class="pill pill-w">ACTIVE</span>';
  const liveErrPill = d.live_price_error ? '<span class="pill pill-warn">WARN</span>' : '<span class="pill pill-w">LIVE 5S</span>';
  const tgPill = sys.telegram_configured ? '<span class="pill pill-w">ACTIVE</span>' : '<span class="pill pill-warn">OFF / UNCONFIGURED</span>';

  document.getElementById('systemCards').innerHTML = `
    <div class="card" style="margin-bottom:0;">
      <div class="card-head" style="margin-bottom:10px;">
        <h3 class="card-title">1H Auto-Trade Scanner</h3>
        ${errPill}
      </div>
      <div class="kv-list">
        <div class="kv-row"><span class="kv-k">Auto Paper Execution</span><span class="kv-v pos">ACTIVE (Closed 1H Bars)</span></div>
        <div class="kv-row"><span class="kv-k">Started (UTC)</span><span class="kv-v">${esc(fmtDatePair(d.started_at_utc))}</span></div>
        <div class="kv-row"><span class="kv-k">Last 1H Poll</span><span class="kv-v">${esc(fmtDatePair(d.last_poll_utc))}</span></div>
        <div class="kv-row"><span class="kv-k">Scanner Interval</span><span class="kv-v">${esc(sys.poll_interval_seconds || 60)}s (Lookback ${esc(sys.lookback_hours || 300)}h)</span></div>
        <div class="kv-row"><span class="kv-k">Scanner Error</span><span class="kv-v ${d.last_error ? 'neg' : ''}">${esc(d.last_error || 'None')}</span></div>
      </div>
    </div>

    <div class="card" style="margin-bottom:0;">
      <div class="card-head" style="margin-bottom:10px;">
        <h3 class="card-title">5-Second Live Price Feed</h3>
        ${liveErrPill}
      </div>
      <div class="kv-list">
        <div class="kv-row"><span class="kv-k">Feed Mode</span><span class="kv-v">Display-Only (No Strategy Impact)</span></div>
        <div class="kv-row"><span class="kv-k">Poll Cadence</span><span class="kv-v">${esc(sys.live_price_poll_seconds || 5)}s</span></div>
        <div class="kv-row"><span class="kv-k">Last Live Tick</span><span class="kv-v">${esc(fmtDatePair(d.live_price_poll_utc))}</span></div>
        <div class="kv-row"><span class="kv-k">Live Orders</span><span class="kv-v">DISABLED (Paper Mode)</span></div>
        <div class="kv-row"><span class="kv-k">Price Feed Error</span><span class="kv-v ${d.live_price_error ? 'warn' : ''}">${esc(d.live_price_error || 'None')}</span></div>
      </div>
    </div>

    <div class="card" style="margin-bottom:0;">
      <div class="card-head" style="margin-bottom:10px;">
        <h3 class="card-title">Telegram Alert Diagnostics</h3>
        ${tgPill}
      </div>
      <div class="kv-list">
        <div class="kv-row"><span class="kv-k">TELEGRAM_ENABLED</span><span class="kv-v">${sys.telegram_enabled ? 'true' : 'false'}</span></div>
        <div class="kv-row"><span class="kv-k">Credentials</span><span class="kv-v">${sys.telegram_configured ? 'Configured' : 'Missing / Disabled'}</span></div>
        <div class="kv-row"><span class="kv-k">Trade Open Alerts</span><span class="kv-v">ON (Deduplicated)</span></div>
        <div class="kv-row"><span class="kv-k">Trade Close Alerts</span><span class="kv-v">${sys.telegram_alert_on_close ? 'ON' : 'OFF'}</span></div>
        <div class="kv-row"><span class="kv-k">Dashboard Auth</span><span class="kv-v mono">${esc((sys.dashboard_host || '127.0.0.1') + ':' + (sys.dashboard_port || 8787))} (.env)</span></div>
      </div>
    </div>
  `;
}

function resetEventFilters() {
  document.getElementById('eLevel').value = 'ALL';
  document.getElementById('eSource').value = 'ALL';
  document.getElementById('eSearch').value = '';
  renderEventsTab();
}

function renderEventsTab() {
  const lvl = document.getElementById('eLevel').value;
  const src = document.getElementById('eSource').value;
  const q = document.getElementById('eSearch').value.trim().toLowerCase();

  const rows = state.events.filter(e => {
    if (lvl !== 'ALL' && e.level !== lvl) return false;
    if (src !== 'ALL' && e.model_key !== src) return false;
    if (q) {
      const hay = `${e.ts_utc} ${e.level} ${e.model_key} ${e.message}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const box = document.getElementById('eventsBox');
  if (!rows.length) {
    box.innerHTML = `
      <div class="empty">
        <div class="empty-title">No matching system events</div>
        <div class="empty-sub">Startup events, auto-executed paper trades, and Telegram alert logs appear here.</div>
      </div>`;
    return;
  }

  box.innerHTML = `<div class="events-list">${rows.map(e => {
    const lvlCls = e.level === 'ERROR' ? 'pill-l' : (e.level === 'WARN' ? 'pill-warn' : 'pill-neutral');
    const srcHtml = VALID_MODELS.includes(e.model_key)
      ? modelBadge(e.model_key, e.model_key)
      : `<span class="pill pill-open">${esc(e.model_key)}</span>`;
    return `<div class="ev-row">
      <span class="mono muted">${esc(fmtDatePair(e.ts_utc))}</span>
      <span><span class="pill ${lvlCls}">${esc(e.level)}</span></span>
      <span>${srcHtml}</span>
      <span class="ev-msg">${esc(e.message)}</span>
    </div>`;
  }).join('')}</div>`;
}

function openTradeModal(tradeUid) {
  const t = state.trades.find(x => x.trade_uid === tradeUid);
  if (!t) return;
  const isOpen = t.status === 'OPEN';
  const pnl = isOpen ? (t.unrealized_pnl_usd ?? (t.unrealized_r * t.risk_usd)) : t.pnl_usd;
  document.getElementById('modalTitle').textContent = `${t.coin} · ${t.model_name}`;
  document.getElementById('modalSub').textContent = t.trade_uid;
  const items = [
    ['Status', isOpen ? 'OPEN' : `CLOSED (${t.outcome} · ${t.exit_reason})`],
    ['Model / Weight', `${t.model_name} · ${Number(t.risk_weight).toFixed(2)}R`],
    ['Entry Price', fmtPrice(t.entry_price)],
    [isOpen ? '5s Live Mark Price' : 'Exit Price', fmtPrice(isOpen ? t.mark_price : t.exit_price)],
    ['Initial Stop Loss', fmtPrice(t.initial_sl)],
    ['Current Trailing SL', fmtPrice(t.current_sl)],
    ['Take Profit', fmtPrice(t.tp_price)],
    ['Peak Price', fmtPrice(t.peak_price)],
    ['Risk / Notional', `${fmtUsd(t.risk_usd)} / ${fmtUsd(t.notional_usd)}`],
    ['Duration', fmtDuration(t.duration_seconds)],
    [isOpen ? 'Unrealized R' : 'Gross / Net R', isOpen ? fmtR(t.unrealized_r) : `${fmtR(t.gross_r)} / ${fmtR(t.net_r)}`],
    [isOpen ? 'Est. Fee R' : 'Fee R', isOpen ? `~-${Number(t.est_fee_r || 0).toFixed(3)}R` : `-${Number(t.fee_r).toFixed(3)}R`],
    [isOpen ? 'Unrealized PnL' : 'Realized PnL', fmtUsd(pnl)],
    ['Trail Rule', t.trail_rule],
    ['Entry Time (UTC)', fmtDatePair(t.entry_time)],
    ['Exit Time (UTC)', fmtDatePair(t.exit_time)],
  ];
  document.getElementById('modalBody').innerHTML = items.map(([k, v]) => `
    <div class="modal-item">
      <div class="k">${esc(k)}</div>
      <div class="v">${esc(v)}</div>
    </div>`).join('');
  document.getElementById('tradeModal').classList.add('open');
}

function closeTradeModal() { document.getElementById('tradeModal').classList.remove('open'); }
function closeModalOnBackdrop(ev) { if (ev.target && ev.target.id === 'tradeModal') closeTradeModal(); }
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') closeTradeModal(); });

async function loadAll() {
  const [sRes, tRes, eRes] = await Promise.all([
    fetch('/api/summary'),
    fetch('/api/trades?model=ALL&coin=ALL&status=ALL&limit=1000'),
    fetch('/api/events?limit=120'),
  ]);
  if (sRes.status === 401 || tRes.status === 401 || eRes.status === 401) {
    window.location = '/login';
    return;
  }

  const d = await sRes.json();
  const trades = await tRes.json();
  const events = await eRes.json();
  state.summary = d;
  state.trades = trades;
  state.events = events;

  const hasErr = Boolean(d.last_error || d.live_price_error);
  const dot = document.getElementById('scannerDot');
  dot.className = 'pulse-dot' + (d.last_error ? ' err' : '');
  const chip = document.getElementById('feedHealthChip');
  chip.className = 'sys-chip ' + (hasErr ? 'chip-err' : 'chip-active');
  chip.textContent = `FEED: 1H ${d.last_error ? 'ERR' : 'OK'} · 5S ${d.live_price_error ? 'ERR' : 'OK'}`;

  document.getElementById('metaLine').textContent =
    `Started: ${fmtDatePair(d.started_at_utc)} · 1H Bar Poll: ${fmtDatePair(d.last_poll_utc)} · 5s Price Tick: ${fmtIstShort(d.live_price_poll_utc)}` +
    (d.last_error ? ` · ERR: ${d.last_error}` : '');

  const totalOpen = d.per_model.reduce((a, m) => a + Number(m.open_trades || 0), 0);
  const totalClosed = d.per_model.reduce((a, m) => a + Number(m.trades || 0), 0);
  const openPill = document.getElementById('tabOpenCount');
  openPill.textContent = String(totalOpen);
  openPill.className = 'tab-pill' + (totalOpen > 0 ? ' live' : '');
  document.getElementById('tabClosedCount').textContent = String(totalClosed);

  const evPill = document.getElementById('tabEventsCount');
  evPill.textContent = String(events.length);
  evPill.className = 'tab-pill' + (hasErr ? ' err' : '');

  renderScorecards(d);
  renderSelectedModelChart();
  renderCoinStrip(d);
  renderDashboardOpenSummary(trades);
  renderModelsTab(d);
  renderCoinsTab(d);
  renderOpenTradesTab();
  renderHistoryTab();
  renderSystemCards(d);
  renderEventsTab();
  updateClock();
}

async function manualRefresh() {
  const btn = document.getElementById('refreshBtn');
  btn.disabled = true;
  btn.textContent = 'Refreshing...';
  try {
    await loadAll();
  } finally {
    btn.disabled = false;
    btn.textContent = 'Refresh Now';
  }
}

switchTab(getInitialTab());
loadAll();
updateClock();
setInterval(loadAll, POLL_LIVE_MS);
setInterval(updateClock, 1000);
</script>
</body>
</html>"""


def _render_dashboard_page(settings: PaperTraderSettings) -> str:
    coins_opts = "".join(f'<option value="{c}">{c}</option>' for c in COINS_6)
    tg_on = bool(settings.telegram_enabled and settings.telegram_bot_token and settings.telegram_chat_id)
    tg_badge_text = "Telegram: ON" if tg_on else "Telegram: OFF"
    tg_badge_class = "badge-tg-on" if tg_on else "badge-tg-off"
    live_poll_ms = max(1, settings.live_price_poll_seconds) * 1000
    return (
        _DASHBOARD_HTML.replace("__COINS_OPTS__", coins_opts)
        .replace("__TG_BADGE_TEXT__", tg_badge_text)
        .replace("__TG_BADGE_CLASS__", tg_badge_class)
        .replace("__LIVE_POLL_MS__", str(live_poll_ms))
    )


def _enrich_trades(rows: list[dict[str, Any]], specs: list[ModelSpec]) -> list[dict[str, Any]]:
    """Attach estimated fee R for open trades, unrealized PnL USD, and duration seconds."""
    spec_map = {s.key: s for s in specs}
    now_ms = int(time.time() * 1000)
    enriched: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        entry_ts = int(item.get("entry_ts_ms") or 0)
        if item.get("status") == "OPEN":
            spec = spec_map.get(item.get("model_key", ""))
            fee_rate = spec.config.fee_rate if spec else 0.0005
            slip_rate = spec.config.slippage_rate if spec else 0.0002
            risk_quote = float(item.get("risk_quote") or 0.0)
            if risk_quote > 0:
                est_fee = compute_fee_r(
                    float(item["entry_price"]),
                    float(item["mark_price"]),
                    risk_quote,
                    fee_rate,
                    slip_rate,
                )
            else:
                est_fee = 0.0
            item["est_fee_r"] = round(est_fee, 4)
            item["unrealized_pnl_usd"] = round(float(item.get("unrealized_r") or 0.0) * float(item.get("risk_usd") or 0.0), 2)
            item["duration_seconds"] = max(0, (now_ms - entry_ts) // 1000) if entry_ts > 0 else 0
        else:
            exit_ts = int(item.get("exit_ts_ms") or entry_ts)
            item["est_fee_r"] = round(float(item.get("fee_r") or 0.0), 4)
            item["duration_seconds"] = max(0, (exit_ts - entry_ts) // 1000) if entry_ts > 0 else 0
        enriched.append(item)
    return enriched


def make_dashboard_server(
    settings: PaperTraderSettings,
    storage: PaperStorage,
    specs: list[ModelSpec],
) -> ThreadingHTTPServer:
    """Create the authenticated ThreadingHTTPServer."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep console/log clean; lifecycle logged to PaperStorage

        def _is_authenticated(self) -> bool:
            raw_cookie = self.headers.get("Cookie", "")
            if not raw_cookie:
                return False
            cookie = SimpleCookie()
            cookie.load(raw_cookie)
            morsel = cookie.get(COOKIE_NAME)
            if not morsel:
                return False
            return verify_session_token(
                morsel.value,
                settings.dashboard_username,
                settings.dashboard_session_secret,
            )

        def _send_html(self, status: int, body: str, headers: list[tuple[str, str]] | None = None) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if headers:
                for k, v in headers:
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, payload: Any) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location: str, headers: list[tuple[str, str]] | None = None) -> None:
            self.send_response(302)
            self.send_header("Location", location)
            if headers:
                for k, v in headers:
                    self.send_header(k, v)
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/health":
                self._send_json(200, {"status": "ok"})
                return

            if path == "/login":
                if self._is_authenticated():
                    self._redirect("/")
                    return
                self._send_html(200, _render_login_page())
                return

            if not self._is_authenticated():
                if path.startswith("/api/"):
                    self._send_json(401, {"error": "Unauthorized"})
                else:
                    self._redirect("/login")
                return

            if path == "/":
                self._send_html(200, _render_dashboard_page(settings))
                return

            if path == "/api/summary":
                summary = storage.build_dashboard_summary(specs, settings.initial_capital_usd)
                summary["system"] = {
                    "telegram_enabled": settings.telegram_enabled,
                    "telegram_configured": bool(
                        settings.telegram_enabled and settings.telegram_bot_token and settings.telegram_chat_id
                    ),
                    "telegram_alert_on_close": settings.telegram_alert_on_close,
                    "telegram_alert_on_lifecycle": settings.telegram_alert_on_lifecycle,
                    "poll_interval_seconds": settings.poll_interval_seconds,
                    "live_price_poll_seconds": settings.live_price_poll_seconds,
                    "lookback_hours": settings.lookback_hours,
                    "base_risk_pct": settings.base_risk_pct,
                    "dashboard_host": settings.dashboard_host,
                    "dashboard_port": settings.dashboard_port,
                    "server_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                self._send_json(200, summary)
                return

            if path == "/api/trades":
                qs = urllib.parse.parse_qs(parsed.query)
                model = qs.get("model", ["ALL"])[0]
                coin = qs.get("coin", ["ALL"])[0]
                status = qs.get("status", ["ALL"])[0]
                try:
                    limit = max(1, min(2000, int(qs.get("limit", ["500"])[0])))
                except ValueError:
                    limit = 500
                rows = storage.list_trades(model_key=model, coin=coin, status=status, limit=limit)
                self._send_json(200, _enrich_trades(rows, specs))
                return

            if path == "/api/events":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    limit = max(1, min(500, int(qs.get("limit", ["100"])[0])))
                except ValueError:
                    limit = 100
                self._send_json(200, storage.list_events(limit=limit))
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else ""

            if path == "/login":
                form = urllib.parse.parse_qs(raw_body)
                user = form.get("username", [""])[0]
                pwd = form.get("password", [""])[0]
                user_ok = hmac.compare_digest(user, settings.dashboard_username)
                pwd_ok = hmac.compare_digest(pwd, settings.dashboard_password)
                if user_ok and pwd_ok:
                    token = sign_session_token(settings.dashboard_username, settings.dashboard_session_secret)
                    cookie_hdr = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SECONDS}"
                    self._redirect("/", [("Set-Cookie", cookie_hdr)])
                    return
                self._send_html(401, _render_login_page("Invalid username or password."))
                return

            if path == "/logout":
                cookie_hdr = f"{COOKIE_NAME}=deleted; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
                self._redirect("/login", [("Set-Cookie", cookie_hdr)])
                return

            self._send_json(404, {"error": "Not found"})

    return ThreadingHTTPServer((settings.dashboard_host, settings.dashboard_port), Handler)
