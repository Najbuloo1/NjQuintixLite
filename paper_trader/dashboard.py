"""Authenticated HTTP web dashboard for the 3-model paper-trading system."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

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
<title>3-Model Paper Trader — Login</title>
<style>
  body {{ margin:0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background:#0b1020; color:#e5e7eb; display:flex; align-items:center; justify-content:center; min-height:100vh; }}
  .card {{ background:#141b2d; border:1px solid #26314d; border-radius:12px; padding:32px; width:360px; box-shadow:0 20px 50px rgba(0,0,0,.45); }}
  h1 {{ margin:0 0 6px; font-size:20px; color:#f8fafc; }}
  p {{ margin:0 0 22px; font-size:13px; color:#94a3b8; }}
  label {{ display:block; font-size:12px; color:#cbd5e1; margin-bottom:6px; }}
  input {{ width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px; border:1px solid #334155;
           background:#0f172a; color:#f8fafc; margin-bottom:16px; font-size:14px; }}
  button {{ width:100%; padding:11px; border:0; border-radius:8px; background:#3b82f6; color:#fff;
            font-weight:600; font-size:14px; cursor:pointer; }}
  button:hover {{ background:#2563eb; }}
  .err {{ background:#7f1d1d; border:1px solid #dc2626; color:#fecaca; padding:10px 12px; border-radius:8px;
          font-size:13px; margin-bottom:16px; }}
</style>
</head>
<body>
  <form class="card" method="POST" action="/login">
    <h1>Paper Trading Terminal</h1>
    <p>Sign in with your <code>.env</code> dashboard credentials</p>
    {err_html}
    <label for="username">Username</label>
    <input id="username" name="username" type="text" autocomplete="username" required />
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required />
    <button type="submit">Sign In</button>
  </form>
</body>
</html>"""


def _render_dashboard_page(settings: PaperTraderSettings) -> str:
    coins_opts = "".join(f'<option value="{c}">{c}</option>' for c in COINS_6)
    tg_badge = "Telegram: ON" if (settings.telegram_enabled and settings.telegram_bot_token and settings.telegram_chat_id) else "Telegram: OFF"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>3-Model Breakout-Retest Paper Dashboard</title>
<style>
  :root {{ --bg:#0b1020; --panel:#131a2c; --border:#24304a; --text:#e2e8f0; --muted:#94a3b8; --green:#22c55e; --red:#ef4444; --blue:#3b82f6; --amber:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; padding:20px; }}
  .wrap {{ max-width:1420px; margin:0 auto; }}
  .topbar {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:12px; margin-bottom:18px; }}
  .title h1 {{ margin:0; font-size:21px; }}
  .title .sub {{ font-size:12px; color:var(--muted); margin-top:4px; }}
  .actions {{ display:flex; align-items:center; gap:10px; }}
  .badge {{ padding:5px 10px; border-radius:999px; font-size:12px; border:1px solid var(--border); background:var(--panel); }}
  .btn {{ padding:7px 13px; border-radius:8px; border:1px solid var(--border); background:#1e293b; color:var(--text); cursor:pointer; font-size:13px; }}
  .btn:hover {{ background:#273549; }}
  .btn-danger {{ background:#7f1d1d; border-color:#991b1b; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:12px; margin-bottom:18px; }}
  .kpi {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:14px; }}
  .kpi .k {{ font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }}
  .kpi .v {{ font-size:20px; font-weight:700; margin-top:6px; }}
  .card {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:16px; margin-bottom:18px; overflow-x:auto; }}
  .card h2 {{ margin:0 0 12px; font-size:15px; color:#f8fafc; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:right; padding:8px 10px; border-bottom:1px solid #1e293b; white-space:nowrap; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; }}
  th:first-child, td:first-child, th.left, td.left {{ text-align:left; }}
  .pos {{ color:var(--green); }} .neg {{ color:var(--red); }} .warn {{ color:var(--amber); }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; }}
  .pill-open {{ background:rgba(59,130,246,.2); color:#93c5fd; }}
  .pill-w {{ background:rgba(34,197,94,.2); color:#86efac; }}
  .pill-l {{ background:rgba(239,68,68,.2); color:#fca5a5; }}
  .filters {{ display:flex; flex-wrap:wrap; gap:10px; margin-bottom:12px; align-items:center; }}
  select {{ background:#0f172a; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:6px 10px; font-size:13px; }}
  svg {{ width:100%; height:200px; display:block; }}
  .events {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12px; max-height:190px; overflow-y:auto; }}
  .ev {{ padding:4px 0; border-bottom:1px solid #1e293b; color:#cbd5e1; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="title">
      <h1>3-Model Breakout-Retest Paper Trading Dashboard</h1>
      <div class="sub" id="metaLine">Loading state...</div>
    </div>
    <div class="actions">
      <span class="badge">{tg_badge}</span>
      <button class="btn" onclick="loadAll()">Refresh Now</button>
      <form method="POST" action="/logout" style="margin:0;"><button class="btn btn-danger" type="submit">Logout</button></form>
    </div>
  </div>

  <div class="kpis" id="kpis"></div>

  <div class="card">
    <h2>Combined Portfolio Equity & Cumulative Weighted Net R</h2>
    <div id="chartBox"></div>
  </div>

  <div class="card">
    <h2>3-Model Performance Summary</h2>
    <table id="modelTable"></table>
  </div>

  <div class="card">
    <h2>Per-Coin Breakdown (BTC, SOL, BNB, LINK, AVAX, XRP)</h2>
    <table id="coinTable"></table>
  </div>

  <div class="card">
    <h2>Trade Log (Open & Closed)</h2>
    <div class="filters">
      <label>Model:
        <select id="fModel" onchange="loadTrades()">
          <option value="ALL">ALL Models</option>
          <option value="combo2">combo2 (Primary Core)</option>
          <option value="runner">diag_trail3.5 + RSI>=58 (Runner)</option>
          <option value="ctrl_02">ctrl_02 (Control)</option>
        </select>
      </label>
      <label>Coin:
        <select id="fCoin" onchange="loadTrades()">
          <option value="ALL">ALL Coins</option>
          {coins_opts}
        </select>
      </label>
      <label>Status:
        <select id="fStatus" onchange="loadTrades()">
          <option value="ALL">ALL</option>
          <option value="OPEN">OPEN</option>
          <option value="CLOSED">CLOSED</option>
        </select>
      </label>
    </div>
    <table id="tradesTable"></table>
  </div>

  <div class="card">
    <h2>Recent System & Alert Events</h2>
    <div class="events" id="eventsBox"></div>
  </div>
</div>

<script>
function fmtR(v) {{
  if (v === null || v === undefined) return '—';
  const n = Number(v);
  return (n >= 0 ? '+' : '') + n.toFixed(3) + 'R';
}}
function clsR(v) {{
  if (v === null || v === undefined) return '';
  return Number(v) >= 0 ? 'pos' : 'neg';
}}
function fmtUsd(v) {{
  if (v === null || v === undefined) return '—';
  const n = Number(v);
  return (n < 0 ? '-$' : '$') + Math.abs(n).toFixed(2);
}}

function renderChart(curve) {{
  if (!curve || curve.length < 2) {{
    document.getElementById('chartBox').innerHTML = '<div style="color:#94a3b8;font-size:13px;">Waiting for first closed trade to plot equity curve...</div>';
    return;
  }}
  const w = 1000, h = 190, pad = 30;
  const vals = curve.map(p => p.cum_net_r);
  const minV = Math.min(0, ...vals), maxV = Math.max(0.5, ...vals);
  const span = (maxV - minV) || 1;
  const pts = curve.map((p, i) => {{
    const x = pad + (i / (curve.length - 1)) * (w - 2 * pad);
    const y = h - pad - ((p.cum_net_r - minV) / span) * (h - 2 * pad);
    return `${{x.toFixed(1)}},${{y.toFixed(1)}}`;
  }}).join(' ');
  const zeroY = h - pad - ((0 - minV) / span) * (h - 2 * pad);
  document.getElementById('chartBox').innerHTML = `
    <svg viewBox="0 0 ${{w}} ${{h}}" preserveAspectRatio="none">
      <line x1="${{pad}}" y1="${{zeroY}}" x2="${{w-pad}}" y2="${{zeroY}}" stroke="#334155" stroke-dasharray="4 4"/>
      <polyline fill="none" stroke="#3b82f6" stroke-width="2.5" points="${{pts}}"/>
      <text x="${{pad}}" y="16" fill="#94a3b8" font-size="11">Max: ${{fmtR(maxV)}} | Min: ${{fmtR(minV)}} | Current: ${{fmtR(vals[vals.length-1])}}</text>
    </svg>`;
}}

async function loadSummary() {{
  const res = await fetch('/api/summary');
  if (res.status === 401) {{ window.location = '/login'; return; }}
  const d = await res.json();
  const o = d.overall;
  document.getElementById('metaLine').textContent = `Started: ${{d.started_at_utc}} | Last 1H Poll: ${{d.last_poll_utc}}${{d.last_error ? ' | ERR: ' + d.last_error : ''}}`;
  document.getElementById('kpis').innerHTML = `
    <div class="kpi"><div class="k">Initial Capital</div><div class="v">${{fmtUsd(d.initial_capital_usd)}}</div></div>
    <div class="kpi"><div class="k">Live Equity</div><div class="v ${{clsR(d.equity_usd - d.initial_capital_usd)}}">${{fmtUsd(d.equity_usd)}}</div></div>
    <div class="kpi"><div class="k">Cum Net R (Unweighted)</div><div class="v ${{clsR(o.cum_net_r)}}">${{fmtR(o.cum_net_r)}}</div></div>
    <div class="kpi"><div class="k">Weighted Net R</div><div class="v ${{clsR(o.weighted_net_r)}}">${{fmtR(o.weighted_net_r)}}</div></div>
    <div class="kpi"><div class="k">Unrealized R (Weighted)</div><div class="v ${{clsR(d.unrealized_r)}}">${{fmtR(d.unrealized_r)}}</div></div>
    <div class="kpi"><div class="k">Win Rate / Closed</div><div class="v">${{o.win_rate_pct.toFixed(2)}}% (${{o.trades}})</div></div>
    <div class="kpi"><div class="k">Open Trades</div><div class="v">${{o.open_trades}}</div></div>
    <div class="kpi"><div class="k">Max DD / Streak</div><div class="v">${{o.max_drawdown_r.toFixed(2)}}R / ${{o.longest_losing_streak}}</div></div>
  `;
  renderChart(d.equity_curve);

  const mHead = '<tr><th>Model</th><th>Role</th><th>Weight</th><th>Open</th><th>Closed</th><th>T/30d</th><th>Win Rate</th><th>Avg Gross R</th><th>Avg Fee R</th><th>Avg Net R</th><th>Cum Net R</th><th>Weighted R</th><th>PnL ($)</th><th>Max DD</th><th>Max Streak</th></tr>';
  const mRows = d.per_model.map(m => `<tr>
    <td class="left"><b>${{m.model_name}}</b><br><span style="font-size:11px;color:#94a3b8">${{m.trail_rule}}</span></td>
    <td class="left">${{m.role}}</td>
    <td>${{m.risk_weight.toFixed(2)}}R</td>
    <td>${{m.open_trades}}</td><td>${{m.trades}}</td><td>${{m.trades_per_30d.toFixed(2)}}</td>
    <td>${{m.win_rate_pct.toFixed(2)}}%</td><td>${{fmtR(m.avg_gross_r)}}</td><td>-${{m.avg_fee_r.toFixed(3)}}R</td>
    <td class="${{clsR(m.avg_net_r)}}">${{fmtR(m.avg_net_r)}}</td>
    <td class="${{clsR(m.cum_net_r)}}">${{fmtR(m.cum_net_r)}}</td>
    <td class="${{clsR(m.weighted_net_r)}}">${{fmtR(m.weighted_net_r)}}</td>
    <td class="${{clsR(m.cum_pnl_usd)}}">${{fmtUsd(m.cum_pnl_usd)}}</td>
    <td>${{m.max_drawdown_r.toFixed(2)}}R</td><td>${{m.longest_losing_streak}}</td>
  </tr>`).join('');
  const cRow = `<tr style="font-weight:700;background:#0f172a;">
    <td class="left">COMBINED PORTFOLIO</td><td class="left">All 3 Models</td><td>—</td>
    <td>${{o.open_trades}}</td><td>${{o.trades}}</td><td>${{o.trades_per_30d.toFixed(2)}}</td>
    <td>${{o.win_rate_pct.toFixed(2)}}%</td><td>${{fmtR(o.avg_gross_r)}}</td><td>-${{o.avg_fee_r.toFixed(3)}}R</td>
    <td class="${{clsR(o.avg_net_r)}}">${{fmtR(o.avg_net_r)}}</td>
    <td class="${{clsR(o.cum_net_r)}}">${{fmtR(o.cum_net_r)}}</td>
    <td class="${{clsR(o.weighted_net_r)}}">${{fmtR(o.weighted_net_r)}}</td>
    <td class="${{clsR(o.cum_pnl_usd)}}">${{fmtUsd(o.cum_pnl_usd)}}</td>
    <td>${{o.max_drawdown_r.toFixed(2)}}R</td><td>${{o.longest_losing_streak}}</td>
  </tr>`;
  document.getElementById('modelTable').innerHTML = mHead + mRows + cRow;

  const coinHead = '<tr><th>Coin</th><th>Open</th><th>Closed</th><th>T/30d</th><th>Win Rate</th><th>Avg Gross R</th><th>Avg Fee R</th><th>Avg Net R</th><th>Cum Net R</th><th>PnL ($)</th><th>Max DD</th><th>Max Streak</th></tr>';
  const coinRows = d.per_coin.map(c => `<tr>
    <td class="left"><b>${{c.coin}}</b></td><td>${{c.open_trades}}</td><td>${{c.trades}}</td><td>${{c.trades_per_30d.toFixed(2)}}</td>
    <td>${{c.win_rate_pct.toFixed(2)}}%</td><td>${{fmtR(c.avg_gross_r)}}</td><td>-${{c.avg_fee_r.toFixed(3)}}R</td>
    <td class="${{clsR(c.avg_net_r)}}">${{fmtR(c.avg_net_r)}}</td>
    <td class="${{clsR(c.cum_net_r)}}">${{fmtR(c.cum_net_r)}}</td>
    <td class="${{clsR(c.cum_pnl_usd)}}">${{fmtUsd(c.cum_pnl_usd)}}</td>
    <td>${{c.max_drawdown_r.toFixed(2)}}R</td><td>${{c.longest_losing_streak}}</td>
  </tr>`).join('');
  document.getElementById('coinTable').innerHTML = coinHead + coinRows;
}}

async function loadTrades() {{
  const m = document.getElementById('fModel').value;
  const c = document.getElementById('fCoin').value;
  const s = document.getElementById('fStatus').value;
  const res = await fetch(`/api/trades?model=${{encodeURIComponent(m)}}&coin=${{encodeURIComponent(c)}}&status=${{encodeURIComponent(s)}}`);
  if (res.status === 401) {{ window.location = '/login'; return; }}
  const rows = await res.json();
  const head = '<tr><th>Trade ID</th><th>Model</th><th>Coin</th><th>Status</th><th>Entry Time</th><th>Exit Time</th><th>Entry</th><th>Init SL</th><th>Cur SL</th><th>TP</th><th>Mark/Exit</th><th>Weight</th><th>Unr / Net R</th><th>Fee R</th><th>PnL ($)</th><th>Trail / Reason</th></tr>';
  const body = rows.length ? rows.map(r => {{
    const isOpen = r.status === 'OPEN';
    const badge = isOpen ? '<span class="pill pill-open">OPEN</span>' : (r.outcome === 'W' ? '<span class="pill pill-w">WIN</span>' : '<span class="pill pill-l">LOSS</span>');
    const rVal = isOpen ? r.unrealized_r : r.net_r;
    const priceOut = isOpen ? r.mark_price : r.exit_price;
    const pnl = isOpen ? (r.unrealized_r * r.risk_usd) : r.pnl_usd;
    const reason = isOpen ? (r.trail_active ? 'TRAIL ACTIVE' : 'INITIAL SL') : (r.exit_reason || '');
    return `<tr>
      <td class="left"><code>${{r.trade_uid}}</code></td>
      <td class="left">${{r.model_name}}</td>
      <td class="left">${{r.coin}} (${{r.side}})</td>
      <td>${{badge}}</td>
      <td>${{r.entry_time}}</td>
      <td>${{r.exit_time || '—'}}</td>
      <td>${{Number(r.entry_price).toFixed(4)}}</td>
      <td>${{Number(r.initial_sl).toFixed(4)}}</td>
      <td>${{Number(r.current_sl).toFixed(4)}}</td>
      <td>${{Number(r.tp_price).toFixed(4)}}</td>
      <td>${{Number(priceOut).toFixed(4)}}</td>
      <td>${{Number(r.risk_weight).toFixed(2)}}R</td>
      <td class="${{clsR(rVal)}}">${{fmtR(rVal)}}</td>
      <td>${{isOpen ? '—' : '-' + Number(r.fee_r).toFixed(3) + 'R'}}</td>
      <td class="${{clsR(pnl)}}">${{fmtUsd(pnl)}}</td>
      <td>${{reason}}</td>
    </tr>`;
  }}).join('') : '<tr><td colspan="16" class="left" style="color:#94a3b8;">No trades match current filter yet.</td></tr>';
  document.getElementById('tradesTable').innerHTML = head + body;
}}

async function loadEvents() {{
  const res = await fetch('/api/events');
  if (res.status === 401) return;
  const rows = await res.json();
  document.getElementById('eventsBox').innerHTML = rows.length
    ? rows.map(e => `<div class="ev">[${{e.ts_utc}}] <b>${{e.level}}</b> (${{e.model_key}}) ${{e.message}}</div>`).join('')
    : '<div class="ev">No events logged yet.</div>';
}}

async function loadAll() {{
  await Promise.all([loadSummary(), loadTrades(), loadEvents()]);
}}
loadAll();
setInterval(loadAll, 30000);
</script>
</body>
</html>"""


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
                self._send_json(200, summary)
                return

            if path == "/api/trades":
                qs = urllib.parse.parse_qs(parsed.query)
                model = qs.get("model", ["ALL"])[0]
                coin = qs.get("coin", ["ALL"])[0]
                status = qs.get("status", ["ALL"])[0]
                self._send_json(200, storage.list_trades(model_key=model, coin=coin, status=status))
                return

            if path == "/api/events":
                self._send_json(200, storage.list_events(limit=40))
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
