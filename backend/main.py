"""FastAPI app: REST + WebSocket + static frontend.

Run from the risk-dashboard folder:
    python -m uvicorn backend.main:app --host 127.0.0.1 --port 8808
"""
import asyncio
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")  # must happen before risk.py reads ALLOW_LIVE_TRADING

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import bonds
from . import calc
from . import database as db
from . import ffnews
from . import hotnews
from . import econcal
from . import intermarket
from . import killswitch as ks
from . import manager
from . import market
from . import mt5_client as mt5c
from . import copier as copier_mod
from . import ema_bot
from . import po3_bot
from . import risk as riskmod
from . import excursion
from . import stats
from . import suggest as suggest_mod
from . import tunnel
from . import ticker as ticker_mod
from .monitor import monitor

FRONTEND = ROOT / "frontend"
PORT = int(os.environ.get("DESK_PORT", 8813))   # 8808 risk 8809 prop 8810 news 8811 instant 8812 xau50


@asynccontextmanager
async def lifespan(app):
    db.connect()
    if db.get_settings()["news"].get("enabled"):
        ffnews.feed.start()
    monitor.start()
    hotnews.start()              # alerts desk only (Main): FinancialJuice squawk + Discord/beep alerts from boot
    if not mt5c.READ_ONLY:       # a track-only desk has no tunnel and runs no bots
        tunnel.start(port=PORT)
        ema_bot.bot.start()          # polls only while settings.ema.enabled
        po3_bot.bot.start()          # polls only while settings.po3.enabled
        copier_mod.copier.start()    # idles unless settings.copy.enabled
    db.log_event("startup", "Vantage desk backend started", severity="info")
    threading.Thread(target=_contract_audit, daemon=True).start()
    yield
    if not mt5c.READ_ONLY:
        tunnel.stop()
        ema_bot.bot.stop()
        po3_bot.bot.stop()
        copier_mod.copier.stop()
    monitor.stop()
    ffnews.feed.stop()


AUDIT_SYMBOLS = ["XAUUSD", "XAUUSDmicro", "EURUSD", "GBPUSD", "USDJPY",
                 "US30", "NAS100", "BTCUSD"]
contract_audit = {"checked": [], "mismatched": [], "ran_at": None}


def _contract_audit():
    """On start, verify every tradable symbol's specs against the server.

    A broker that misreports trade_tick_value makes every risk number on this
    dashboard a lie. Better to find that in the audit log than in a breach.
    """
    time.sleep(3)   # let MT5 attach first
    for sym in AUDIT_SYMBOLS:
        try:
            r = mt5c.contract_check(sym)
        except Exception:
            continue
        if not r:
            continue
        contract_audit["checked"].append(r)
        if not r["agrees"]:
            contract_audit["mismatched"].append(r)
            db.log_event(
                "contract_mismatch",
                f"{sym}: broker tick specs disagree with the server by "
                f"{r['ratio']}x (tick formula says ${r['formula']}, server says "
                f"${r['server']} for the same move). Risk is computed from the "
                "server, so figures here are correct — but do not trust "
                "tick-value maths from any other tool on this symbol.",
                severity="warning", symbol=sym, details=r)
    contract_audit["ran_at"] = time.time()


app = FastAPI(title="Vantage Desk", lifespan=lifespan)


@app.get("/api/contract-audit")
def get_contract_audit():
    return contract_audit

# ---- remote access: password login + audit trail -------------------------
# Local requests (Host: 127.0.0.1/localhost) pass freely. Anything arriving
# with a foreign Host (the public tunnel, or a DNS-rebinding attempt) must be
# signed in: POST the dashboard password to /login, which sets a signed,
# expiring HttpOnly cookie. There is no secret in the shared link any more.
# Every state-changing request (POST/PUT/PATCH/DELETE), local or remote, is
# written to the event log with the caller's IP and browser.
import hashlib  # noqa: E402
import hmac  # noqa: E402
import os  # noqa: E402
import secrets  # noqa: E402
from urllib.parse import parse_qs  # noqa: E402

from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse  # noqa: E402

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SESSION_DAYS = 7
MAX_FAILS, LOCKOUT_SEC = 5, 15 * 60


def _ensure_env(key, comment):
    val = os.environ.get(key, "").strip()
    if not val:
        val = secrets.token_urlsafe(18 if key == "DASH_PASSWORD" else 24)
        with open(ROOT / ".env", "a", encoding="utf-8") as f:
            f.write(f"\n# {comment}\n{key}={val}\n")
        os.environ[key] = val
    return val


DASH_TOKEN = _ensure_env("DASH_TOKEN", "cookie-signing secret (rotate by deleting)")
DASH_PASSWORD = _ensure_env("DASH_PASSWORD", "dashboard password for remote access (edit freely)")
_SIGN_KEY = hashlib.sha256(f"{DASH_TOKEN}|{DASH_PASSWORD}".encode()).digest()
_fails = {}   # ip -> [count, locked_until]


def _is_local(host_header):
    return (host_header or "").split(":")[0].lower() in LOCAL_HOSTS


def _make_session():
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    return f"{exp}.{hmac.new(_SIGN_KEY, exp.encode(), hashlib.sha256).hexdigest()}"


def _session_ok(cookie):
    try:
        exp, sig = (cookie or "").split(".", 1)
        good = hmac.new(_SIGN_KEY, exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time()
    except Exception:
        return False


def _client(request):
    h = request.headers
    ip = (h.get("cf-connecting-ip")
          or (h.get("x-forwarded-for") or "").split(",")[0].strip()
          or (request.client.host if request.client else "?"))
    return ip, (h.get("user-agent") or "?")[:200]


LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vantage Desk - sign in</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#04060d;
color:#e6e9f2;font-family:system-ui,sans-serif}
form{width:min(340px,86vw);background:#0c111d;border:1px solid #1d2638;border-radius:14px;padding:26px}
h1{font-size:18px;margin:0 0 4px}p{margin:0 0 16px;color:#8a94ab;font-size:13px}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:9px;border:1px solid #26314a;
background:#060a14;color:#e6e9f2;font-size:16px}
button{margin-top:12px;width:100%;padding:12px;border:0;border-radius:9px;background:#2f81f7;
color:#fff;font-size:15px;font-weight:600}
.err{color:#f05656;font-size:13px;margin-top:10px}
</style></head><body><form method="post" action="/login">
<h1>Vantage Desk</h1><p>Enter the dashboard password.</p>
<input type="password" name="password" autofocus autocomplete="current-password" placeholder="Password">
<button type="submit">Sign in</button>__ERR__</form></body></html>"""


def _login_page(msg="", status=200):
    err = f'<div class="err">{msg}</div>' if msg else ""
    return HTMLResponse(LOGIN_PAGE.replace("__ERR__", err), status_code=status,
                        headers={"Cache-Control": "no-store"})


def _set_session(resp, request):
    resp.set_cookie("dash_session", _make_session(), httponly=True, samesite="strict",
                    secure=request.headers.get("x-forwarded-proto") == "https",
                    max_age=SESSION_DAYS * 86400)


@app.middleware("http")
async def no_cache_static(request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/static"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


@app.middleware("http")
async def access_gate(request, call_next):
    ip, ua = _client(request)
    local = _is_local(request.headers.get("host"))
    path = request.url.path

    if not local:
        if path == "/login":
            if request.method != "POST":
                return _login_page()
            rec = _fails.get(ip, [0, 0])
            if rec[1] > time.time():
                return _login_page("Too many attempts. Try again later.", 429)
            body = parse_qs((await request.body()).decode("utf-8", "ignore"))
            given = (body.get("password") or [""])[0]
            if given and secrets.compare_digest(given, DASH_PASSWORD):
                _fails.pop(ip, None)
                resp = RedirectResponse("/", status_code=303)
                _set_session(resp, request)
                db.log_event("remote_login", f"Remote sign-in OK from {ip}",
                             severity="warning", details={"ip": ip, "browser": ua})
                return resp
            rec[0] += 1
            if rec[0] >= MAX_FAILS:
                rec = [0, time.time() + LOCKOUT_SEC]
            _fails[ip] = rec
            db.log_event("remote_login_failed", f"Wrong dashboard password from {ip}",
                         severity="danger", details={"ip": ip, "browser": ua})
            return _login_page("Wrong password.", 401)
        if path == "/logout":
            resp = RedirectResponse("/login", status_code=303)
            resp.delete_cookie("dash_session")
            return resp
        if not _session_ok(request.cookies.get("dash_session", "")):
            if path.startswith(("/api", "/futures/api")):
                return JSONResponse({"detail": "Sign in required"}, status_code=401)
            return RedirectResponse("/login", status_code=303)

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        # harmless on a track-only desk: feed refresh, mute, your own setup tags, starting the terminal app
        if mt5c.READ_ONLY and path not in ("/api/news/refresh", "/api/ui/shared", "/api/trade_tag",
                                           "/api/terminal/open"):
            return JSONResponse({"detail": "This account is track-only: nothing can be changed here."},
                                status_code=403)
        q = f"?{request.url.query}" if request.url.query else ""
        db.log_event("audit_action",
                     f"{request.method} {path} from {'local' if local else ip}",
                     severity="info",
                     details={"ip": ip, "browser": ua, "path": path + q,
                              "via": "local" if local else "remote"})
    return await call_next(request)


class TradeRequest(BaseModel):
    symbol: str
    side: str = Field(pattern="^(buy|sell)$")
    lots: float = Field(gt=0)
    sl: float = Field(default=0.0, ge=0)
    tp: float = Field(default=0.0, ge=0)


class CloseRequest(BaseModel):
    ticket: int


class ArmRequest(BaseModel):
    hours: float = Field(default=24.0, gt=0, le=168)
    reason: str = ""
    flatten_on_arm: bool = False
    close_new: bool = True


class DisarmRequest(BaseModel):
    phrase: str


class StrikeRequest(BaseModel):
    delta: int = Field(default=1, ge=-4, le=4)
    note: str = ""


_trade_lock = threading.Lock()  # serialize validate+execute: no TOCTOU past the rules


def _context():
    """account + positions + day-buckets for the risk engine."""
    account = mt5c.account()
    if account is None:
        raise HTTPException(503, mt5c.last_error() or "MT5 not connected")
    positions = mt5c.positions()
    if positions is None:
        raise HTTPException(503, "MT5 positions unavailable — try again")
    days = stats.daily_buckets(monitor.get_deals())
    return account, positions, days




# ---------------- overview / live ----------------



@app.get("/api/bonds")
def bonds_state(force: bool = False):
    """US Treasury yield curve + auction calendar grouped by day."""
    return bonds.snapshot(force=force)


@app.get("/api/ticker")
def ticker():
    """Day-change % for NAS100 / BTC / XAU / SPX500 (shown beside the top bar)."""
    return {"rows": ticker_mod.snapshot()}


def _since(label, day_start):
    """% move of an intermarket symbol (GOLD / OIL / DXY / NAS) since day_start (epoch s)."""
    from . import synthdxy
    sym = intermarket._sym(label)
    if not sym:
        return None
    off = (_broker_offset_h() or 0) * 3600
    hours = int((time.time() - float(day_start)) // 3600) + 2
    bars = synthdxy.get_rates(sym, "M15", max(8, min(hours * 4 + 8, 400))) or []
    first = next((b for b in bars if b["time"] >= float(day_start) + off), None)
    if not first or not bars:
        return None
    last = bars[-1]["close"]
    return {"symbol": sym, "last": last, "pct": round((last - first["open"]) / first["open"] * 100, 2)}


@app.get("/api/iranbrief")
def iran_brief(day_start: float = 0):
    """Today's major Iran headlines, their tone, and whether oil / gold are moving the Iran way."""
    from . import geoalerts
    if not day_start:
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    hotnews.snapshot(30)                         # keep the wire running
    prices = {}
    for lab in ("OIL", "GOLD", "NAS"):
        try:
            p = _since(lab, day_start)
            if p:
                prices[lab] = p
        except Exception:  # noqa: BLE001
            pass
    return geoalerts.iran_brief(float(day_start), prices or None)


SHARED_UI = ROOT / "data" / "shared_ui.json"      # one file for ALL desks (same code folder)


def _shared_ui():
    try:
        return json.loads(SHARED_UI.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # first run: start from this desk's own saved mute so nothing changes under the user
        return {"mute": bool((db.get_settings().get("ui") or {}).get("mute", False))}


@app.get("/api/ui/shared")
def shared_ui_get():
    """UI state shared by every desk and device -- currently the sound mute."""
    return _shared_ui()


@app.put("/api/ui/shared")
def shared_ui_put(body: dict):
    cur = _shared_ui()
    if "mute" in body:
        cur["mute"] = bool(body["mute"])
    tmp = SHARED_UI.with_suffix(".tmp")
    SHARED_UI.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(cur), encoding="utf-8")
    tmp.replace(SHARED_UI)
    try:                                           # keep the per-desk value in step too
        db.save_settings({"ui": {"mute": cur.get("mute", False)}})
    except Exception:  # noqa: BLE001
        pass
    return cur


@app.get("/api/newsbias")
def news_bias(day_start: float = 0):
    """NAS100 headline bias for today (day_start = the viewer's local midnight, epoch s),
    checked against NAS100's actual move today."""
    from . import newsbias
    if not day_start:
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    price = None
    try:
        # NAS100's move over the SAME window as the headlines (since the viewer's midnight), not the
        # broker's D1 bar -- the broker day rolls over hours earlier and would compare different days
        row = next((r for r in ticker_mod.snapshot() if r.get("label") == "NAS100"), None)
        sym = row and row.get("symbol")
        if sym:
            off = (_broker_offset_h() or 0) * 3600
            hours = int((time.time() - float(day_start)) // 3600) + 2
            bars = mt5c.rates(sym, "M15", max(8, min(hours * 4 + 8, 400))) or []
            start_srv = float(day_start) + off
            first = next((b for b in bars if b["time"] >= start_srv), None)
            if first and bars:
                last = bars[-1]["close"]
                price = {"symbol": sym, "last": last, "since": "midnight",
                         "day_pct": round((last - first["open"]) / first["open"] * 100, 2)}
    except Exception:  # noqa: BLE001 -- MT5 offline: headlines alone
        pass
    return newsbias.nas100(float(day_start), price=price)


@app.get("/api/hotnews")
def hotnews_feed(hours: int = 48):
    """Live headline wire (news feeds + data prints + MT5 fast moves). Not account-specific."""
    return hotnews.snapshot(hours)


@app.get("/api/hotnews/alerts")
def hotnews_alerts(after: int | None = None):
    """Shared hot-headline alerts (written by the alerts desk), so every page on every desk beeps."""
    return hotnews.alerts_since(after)


@app.get("/api/econcal/detail")
def econcal_detail(title: str, country: str = "", indicator: str = "", currency: str = "",
                   around: float = 0, comment: str = ""):
    """Drop-down panel for one calendar event: recent releases + explainer."""
    from . import econdetail
    try:
        return econdetail.detail(country.upper(), title, indicator or None, around or None,
                                 currency or None, comment or None)
    except Exception as e:  # noqa: BLE001 -- network / upstream
        raise HTTPException(502, f"history unavailable: {type(e).__name__}")


class MovesRequest(BaseModel):
    events: list[dict] = Field(default_factory=list)


@app.post("/api/econcal/moves")
def econcal_moves(req: MovesRequest):
    """How gold (and the event's USD pair) moved after each released event, and the RR of trading it
    (backend/newsmove.py). Uses this desk's own MT5 1-minute bars."""
    from . import newsmove
    newsmove.offset_fn = _broker_offset_h
    return {"moves": newsmove.for_events(req.events)}


@app.get("/api/econcal")
def econcal_events(from_ts: float, to_ts: float):
    """Economic calendar, all countries, for [from_ts, to_ts) (epoch seconds)."""
    try:
        return {"events": econcal.range_events(from_ts, to_ts), "fetched_at": time.time()}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001 -- network / upstream
        raise HTTPException(502, f"calendar source unavailable: {type(e).__name__}")


@app.get("/api/news")
def news():
    s = db.get_settings()["news"]
    return ffnews.feed.snapshot(int(s.get("blackout_before_min") or 15),
                                int(s.get("blackout_after_min") or 15),
                                exclude_speeches=s.get("exclude_speeches", True),
                                min_impact=s.get("min_impact", "High"))


@app.get("/api/imview/bars")
def imview_bars(label: str, tf: str = "", count: int = 0, mode: str = "intraday"):
    from . import imview
    sym, bs = imview.bars(label.upper(), tf or None, count or None, mode=mode)
    if not bs:
        raise HTTPException(404, f"no data for {label}")
    return {"symbol": sym, "bars": bs, "offset_h": _broker_offset_h()}


@app.get("/api/imview/analysis")
def imview_analysis(mode: str = "intraday"):
    from . import imview
    return imview.analysis(mode)


@app.get("/api/intermarket")
def intermarket_state():
    return intermarket.snapshot(db.get_settings())


@app.post("/api/news/refresh")
def news_refresh():
    """Re-pull the economic calendar + actuals now, then return the fresh snapshot."""
    did = ffnews.feed.refresh_now()
    out = news()
    out["refreshed"] = did
    return out


# ---------------- calculators ----------------

class LotSizeReq(BaseModel):
    symbol: str
    balance: float = Field(gt=0)
    risk_pct: float = Field(default=1.0, ge=0)
    sl_pips: float | None = Field(default=None, gt=0)
    sl_price: float | None = Field(default=None, gt=0)
    entry: float | None = Field(default=None, gt=0)
    pip_size: float | None = Field(default=None, gt=0)
    side: str = Field(default="buy", pattern="^(buy|sell)$")
    risk_money: float | None = None


class PositionReq(BaseModel):
    symbol: str
    lots: float = Field(gt=0)


class MarginReq(BaseModel):
    symbol: str
    lots: float = Field(gt=0)
    side: str = Field(default="buy", pattern="^(buy|sell)$")
    price: float | None = None


class PLReq(BaseModel):
    symbol: str
    side: str = Field(pattern="^(buy|sell)$")
    lots: float = Field(gt=0)
    entry: float = Field(gt=0)
    exit_price: float = Field(gt=0)


class SwapReq(BaseModel):
    symbol: str
    lots: float = Field(gt=0)
    side: str = Field(default="buy", pattern="^(buy|sell)$")
    nights: int = Field(default=1, ge=1, le=365)


class ConvertReq(BaseModel):
    amount: float
    from_ccy: str
    to_ccy: str


def _calc(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/calc/lot-size")
def calc_lot_size(r: LotSizeReq):
    return _calc(calc.lot_size, r.symbol, r.balance, r.risk_pct,
                 sl_pips=r.sl_pips, risk_money=r.risk_money,
                 sl_price=r.sl_price, entry=r.entry, pip_size=r.pip_size,
                 side=r.side)


@app.post("/api/calc/position-size")
def calc_position(r: PositionReq):
    return _calc(calc.position_size, r.symbol, r.lots)


@app.post("/api/calc/margin")
def calc_margin_ep(r: MarginReq):
    return _calc(calc.margin, r.symbol, r.lots, r.side, r.price)


@app.post("/api/calc/profit-loss")
def calc_pl(r: PLReq):
    return _calc(calc.profit_loss, r.symbol, r.side, r.lots, r.entry, r.exit_price)


@app.post("/api/calc/swap")
def calc_swap(r: SwapReq):
    return _calc(calc.swap, r.symbol, r.lots, r.side, r.nights)


@app.post("/api/calc/convert")
def calc_convert(r: ConvertReq):
    return _calc(calc.convert, r.amount, r.from_ccy, r.to_ccy)


@app.get("/api/calc/leverage")
def calc_leverage(symbols: str = "gold"):
    """Margin cost and EFFECTIVE leverage per symbol, priciest first.

    symbols="gold" (default) scans every gold variant; "all" scans the majors;
    or pass a comma-separated list.
    """
    if symbols == "gold":
        sel = "gold"
    elif symbols in ("", "all"):
        sel = None
    else:
        sel = [x for x in symbols.split(",") if x.strip()]
    return _calc(calc.leverage_scan, sel)


@app.get("/api/calc/pairs")
def calc_pairs(q: str = ""):
    """Symbols for the pair picker, majors first."""
    names = mt5c.all_symbol_names()
    ql = q.strip().upper()
    if ql:
        names = [n for n in names if ql in n.upper()]
    majors = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF",
              "NZDUSD", "XAUUSD", "XAGUSD", "BTCUSD"]

    def rank(n):
        u = n.upper()
        for i, m in enumerate(majors):
            if u.startswith(m):
                return (0, i, len(n))
        return (1, 0, len(n))

    return {"symbols": sorted(names, key=rank)[:60]}


@app.get("/api/candles")
def candles(symbol: str, tf: str = "M5", count: int = 200):
    """OHLC bars for the live-positions charts, oldest first."""
    bars = mt5c.rates(symbol, tf, max(10, min(count, 1000)))
    if bars is None:
        raise HTTPException(503, "no candle data (MT5 not connected?)")
    return {"symbol": symbol, "tf": tf, "bars": bars,
            "clock": mt5c.candle_clock(symbol, tf)}


@app.get("/api/market")
def market_check(symbol: str, tf: str = "", multi: bool = True):
    """Trend/chop/volume read for one symbol. multi=true checks M5+M15+H1."""
    try:
        if multi and not tf:
            return market.analyze_multi(symbol)
        return market.analyze(symbol, tf or "M15")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/market/watch")
def market_watch(symbols: str = ""):
    """Condition read across several symbols at once, for a scan table."""
    names = [s.strip() for s in symbols.split(",") if s.strip()]
    if not names:
        positions = mt5c.positions() or []
        names = sorted({p["symbol"] for p in positions})
        if not names:
            # resolve to this broker's own names (XAUUSD+ / XAUUSDz / ...)
            names = [market.resolve_symbol(n) for n in ("XAUUSD", "EURUSD", "GBPUSD")]
    out = []
    for name in names[:12]:
        try:
            r = market.analyze(name, "M15")
            out.append({"symbol": name, "regime": r["regime"],
                        "verdict": r["regime"], "score": r["score"],
                        "headline": r["headline"],
                        "adx": r["metrics"]["adx"],
                        "choppiness": r["metrics"]["choppiness"],
                        "efficiency": r["metrics"]["efficiency"],
                        "volume_ratio": (r["metrics"]["volume"] or {}).get("ratio"),
                        "spread_pct_atr": r["metrics"]["spread_pct_atr"]})
        except ValueError as e:
            out.append({"symbol": name, "error": str(e)})
    return {"symbols": out}


@app.get("/api/manage")
def manage_state():
    """What the auto-manager sees right now, and what would fire."""
    settings = db.get_settings()
    positions = mt5c.positions()
    if positions is None:
        raise HTTPException(503, "MT5 positions unavailable")
    ac = settings["autoclose"]

    def in_scope(p):
        if p["magic"] in set(ac.get("ignore_magics") or []):
            return False
        if ac.get("manual_only", True) and p["magic"] not in (0, db.DASHBOARD_MAGIC):
            return False
        return True

    return {
        "config": settings["manage"],
        "positions": manager.preview(positions, settings, in_scope),
        "out_of_scope": [
            {"ticket": p["ticket"], "symbol": p["symbol"], "magic": p["magic"]}
            for p in positions if not in_scope(p)],
        "dashboard_magic": db.DASHBOARD_MAGIC,
    }


@app.get("/api/po3")
def po3_state():
    """Config, live signal state, and the shadow scorecard vs the backtest."""
    return {
        "config": db.get_settings().get("po3", {}),
        "status": po3_bot.bot.status,
        "summary": po3_bot.bot.summary(),
        "open": po3_bot.open_trade(),
        "magic": po3_bot.MAGIC,
    }

@app.get("/api/po3/trades")
def po3_trades(limit: int = 200):
    return {"trades": po3_bot.get_trades(limit)}

@app.put("/api/po3/config")
async def po3_config(partial: dict):
    """Update bot config. Arming for real takes TWO switches, not one.

    mode='live' alone is not enough — allow_real_account must also be true before
    the bot will trade a non-demo login. That is deliberate: the research behind
    this strategy failed its null tests, so flipping one field by accident must
    not be able to put real orders on the book.
    """
    before = db.get_settings().get("po3", {})
    merged = db.save_settings({"po3": partial})
    after = merged.get("po3", {})
    changed = {k: (before.get(k), after.get(k)) for k in partial if before.get(k) != after.get(k)}
    if changed:
        armed = after.get("mode") == "live" and after.get("enabled")
        db.log_event(
            "po3_config",
            "PO3 bot config changed: "
            + ", ".join(f"{k} {v[0]!r} -> {v[1]!r}" for k, v in changed.items()),
            severity="danger" if armed else "info", details=changed)
    return after

@app.post("/api/po3/reset")
def po3_reset():
    """Wipe the shadow record. Paper trades only — live rows are never deleted."""
    with db._lock:
        cur = db.connect().execute("DELETE FROM po3_trades WHERE mode='paper'")
        db.connect().commit()
    db.log_event("po3_reset", f"PO3 paper record cleared ({cur.rowcount} trades)",
                 severity="info")
    return {"deleted": cur.rowcount}


@app.get("/api/ema")
def ema_state():
    """EMA 9/15 bot: config, live signal per symbol, trades, scorecard."""
    return {"config": db.get_settings().get("ema", {}),
            "status": ema_bot.bot.status,
            "summary": ema_bot.bot.summary(),
            "open": ema_bot.open_trades(),
            "magic": ema_bot.MAGIC}


@app.get("/api/ema/trades")
def ema_trades(limit: int = 200):
    return {"trades": ema_bot.get_trades(limit)}


@app.put("/api/ema/config")
async def ema_config(partial: dict):
    before = db.get_settings().get("ema", {})
    merged = db.save_settings({"ema": partial}).get("ema", {})
    if before.get("mode") != merged.get("mode") or             before.get("enabled") != merged.get("enabled"):
        db.log_event("ema_config",
                     f"EMA bot: enabled={merged.get('enabled')} "
                     f"mode={merged.get('mode')}",
                     severity="warning" if merged.get("mode") == "live" else "info")
    return merged


@app.get("/api/killswitch")
def killswitch_state():
    return ks.state()


@app.post("/api/killswitch/arm")
def killswitch_arm(req: ArmRequest):
    return ks.arm(hours=req.hours, reason=req.reason,
                  flatten_on_arm=req.flatten_on_arm, close_new=req.close_new)


@app.post("/api/killswitch/disarm")
def killswitch_disarm(req: DisarmRequest):
    return ks.disarm(req.phrase)



@app.get("/api/overview")
def overview():
    return monitor.latest


@app.get("/api/calendar/year")
def calendar_year(year: int):
    days = stats.daily_buckets(stats.fetch_deals(1200))
    return stats.year_calendar(days, year)


@app.get("/api/positions")
def get_positions():
    return {"positions": mt5c.positions() or []}


@app.post("/api/positions/close")
def close_position(req: CloseRequest):
    ok, msg, details = mt5c.close_position(req.ticket)
    db.log_event("manual_close",
                 f"Dashboard close of #{req.ticket}: {msg}",
                 severity="info" if ok else "warning",
                 details={"ticket": req.ticket, "ok": ok, "result": details})
    if ok:
        monitor.invalidate_deals()
    return {"ok": ok, "message": msg, "details": details}


class StopRequest(BaseModel):
    ticket: int
    mode: str = Field(pattern="^(c2c|risk_pct)$")
    timeframe: str = "M15"
    buffer_points: float = Field(default=0.0, ge=0)
    risk_pct: float = Field(default=2.0, gt=0, le=100)
    apply: bool = False
    allow_widen: bool = False


def _quote_stop(p, req, acct):
    """Work out where the stop WOULD go. Pure calculation, touches nothing."""
    side = p["side"]
    if req.mode == "c2c":
        # Break-even: the stop goes to the ENTRY price, nothing further. The
        # candle-low/high version lives in auto-manage's trail modes; this
        # button is deliberately the simpler, predictable one -- one click,
        # risk off the table, no dependence on which timeframe is showing.
        buf = req.buffer_points * manager._point(p["symbol"])
        new_sl = (p["price_open"] + buf) if side == "buy"             else (p["price_open"] - buf)
        why = f"break-even — stop to entry {p['price_open']}"
        if buf:
            why += f" +{req.buffer_points} points"
        return new_sl, why

    # risk_pct: place the stop so a full stop-out costs exactly this % of equity.
    # Distance comes from order_calc_profit, never trade_tick_value -- that field
    # is 100x wrong on gold on at least one broker in this repo.
    equity = float(acct.get("equity") or 0)
    if equity <= 0:
        return None, "no equity reading"
    budget = equity * req.risk_pct / 100.0
    entry = p["price_open"]
    probe = mt5c.calc_profit(p["symbol"], side, p["volume"], entry,
                             entry - 1.0 if side == "buy" else entry + 1.0)
    if not probe:
        return None, f"broker will not quote P&L for {p['symbol']}"
    per_unit = abs(probe)                      # account currency per 1.0 of price
    if per_unit <= 0:
        return None, "degenerate P&L quote"
    dist = budget / per_unit
    new_sl = (entry - dist) if side == "buy" else (entry + dist)
    why = (f"{req.risk_pct}% of {money_str(equity)} = {money_str(budget)} "
           f"at {p['volume']} lots -> {dist:.5f} from entry {entry}")
    return new_sl, why


def _outcome_str(o):
    if o.get("unbounded"):
        return "no stop"
    if o.get("locked") is not None:
        return f"locks in {money_str(o['locked'])}"
    if o.get("risk") is None:
        return "unknown"
    return f"risk {money_str(o['risk'])}"


def money_str(v):
    return f"${v:,.2f}"


@app.post("/api/positions/stop")
def set_stop(req: StopRequest):
    pos = [x for x in (mt5c.positions() or []) if x["ticket"] == req.ticket]
    if not pos:
        raise HTTPException(404, f"position {req.ticket} not found")
    p = pos[0]
    acct = mt5c.account() or {}
    new_sl, why = _quote_stop(p, req, acct)
    if new_sl is None:
        raise HTTPException(400, why)

    info = mt5c.symbol_info(p["symbol"])
    digits = (info or {}).get("digits", 5)
    new_sl = round(new_sl, digits)

    def outcome_at(sl):
        """What a stop-out AT `sl` is worth, and whether that is risk at all.

        A stop beyond entry in the profitable direction is not risk -- it is
        locked-in profit. Reporting it as "risk $351" (which this did) inverts
        the meaning of the number the user is being asked to approve.
        """
        if not sl:
            return {"risk": None, "locked": None, "unbounded": True}
        v = mt5c.calc_profit(p["symbol"], p["side"], p["volume"], p["price_open"], sl)
        if v is None:
            return {"risk": None, "locked": None, "unbounded": False}
        v = round(v, 2)
        if v >= 0:
            return {"risk": 0.0, "locked": v, "unbounded": False}
        return {"risk": abs(v), "locked": None, "unbounded": False}

    ob, oa = outcome_at(p.get("sl")), outcome_at(new_sl)
    widens = not manager._is_improvement(p["side"], new_sl, p.get("sl"))

    out = {"ticket": req.ticket, "symbol": p["symbol"], "side": p["side"],
           "volume": p["volume"], "entry": p["price_open"],
           "current_sl": p.get("sl") or None, "new_sl": new_sl,
           "before": ob, "after": oa,
           "risk_before": ob["risk"], "risk_after": oa["risk"],
           "locked_before": ob["locked"], "locked_after": oa["locked"],
           "widens": widens, "reason": why, "applied": False}

    if not req.apply:
        return out
    if widens and not req.allow_widen:
        raise HTTPException(400,
            "that stop moves AWAY from price and increases exposure "
            f"({_outcome_str(ob)} -> {_outcome_str(oa)}). Confirm to widen.")

    ok, msg, details = mt5c.modify_sltp(req.ticket, sl=new_sl)
    db.log_event("manual_stop",
                 f"{req.mode} stop on #{req.ticket} {p['symbol']}: {msg}",
                 severity="info" if ok else "warning",
                 details={"ticket": req.ticket, "mode": req.mode,
                          "new_sl": new_sl, "reason": why, "ok": ok})
    out.update({"applied": ok, "ok": ok, "message": msg, "details": details})
    return out


class PartialRequest(BaseModel):
    ticket: int
    pct: float = Field(default=50.0, gt=0, le=100)
    mode: str = Field(default="pct", pattern="^(pct|runner)$")
    apply: bool = False


@app.post("/api/positions/partial")
def partial_close(req: PartialRequest):
    """Scale out of a position by percentage.

    Quotes first. The reason this needs a quote at all is lot granularity:
    50% of 0.01 lots is 0.005, which no broker accepts, and 50% of 0.03 is
    0.015 which snaps DOWN to 0.01 -- so the fraction you actually get is
    rarely the fraction you asked for. Better to see that before clicking than
    to watch a scale-out silently no-op.
    """
    pos = [x for x in (mt5c.positions() or []) if x["ticket"] == req.ticket]
    if not pos:
        raise HTTPException(404, f"position {req.ticket} not found")
    p = pos[0]
    info = mt5c.symbol_info(p["symbol"])
    if not info:
        raise HTTPException(400, f"no symbol info for {p['symbol']}")

    step = info.get("volume_step") or 0.01
    vmin = info.get("volume_min") or 0.01
    if req.mode == "runner":
        # Bank everything except the smallest lot the broker will carry, so a
        # position stays open to run. Derived from vmin rather than a hardcoded
        # 99.9% -- that number only happens to work when step == vmin.
        want = p["volume"] - vmin
        label = f"all but the {vmin} minimum"
    else:
        want = p["volume"] * req.pct / 100.0
        label = f"{req.pct:g}%"
    lots = round(int(round(want / step, 6)) * step, 8)
    remainder = round(p["volume"] - lots, 8)

    feasible, why = True, ""
    if lots < vmin:
        feasible = False
        why = (f"{label} of {p['volume']} is {want:.4f}, which rounds to "
               f"{lots} — under the {vmin} minimum for {p['symbol']}"
               + (" (position is already the minimum size)"
                  if req.mode == "runner" else ""))
    elif lots >= p["volume"]:
        feasible = False
        why = f"{label} rounds up to the whole position — use close instead"
    elif remainder < vmin:
        feasible = False
        why = (f"closing {lots} would leave {remainder}, under the {vmin} "
               f"minimum — the broker would reject it")
    else:
        why = (f"close {lots} of {p['volume']} lots "
               f"({lots / p['volume'] * 100:.1f}% actual), leaving {remainder}")

    # what that slice banks right now, priced by the server not by tick_value
    exit_px = p.get("price_current") or p["price_open"]
    realized = mt5c.calc_profit(p["symbol"], p["side"], lots,
                                p["price_open"], exit_px) if feasible else None

    out = {"ticket": req.ticket, "symbol": p["symbol"], "side": p["side"],
           "volume": p["volume"], "pct_requested": req.pct,
           "mode": req.mode, "label": label,
           "lots_to_close": lots, "lots_remaining": remainder,
           "pct_actual": round(lots / p["volume"] * 100, 1) if p["volume"] else 0,
           "realized": round(realized, 2) if realized is not None else None,
           "floating_now": p.get("profit"),
           "feasible": feasible, "reason": why, "applied": False}

    if not req.apply:
        return out
    if not feasible:
        raise HTTPException(400, why)

    ok, msg, details = mt5c.close_partial(req.ticket, lots)
    db.log_event("manual_partial",
                 f"Scale-out {label} ({lots} lots) of #{req.ticket} "
                 f"{p['symbol']}: {msg}",
                 severity="info" if ok else "warning",
                 details={"ticket": req.ticket, "pct": req.pct, "lots": lots,
                          "ok": ok, "result": details})
    if ok:
        monitor.invalidate_deals()
    out.update({"applied": ok, "ok": ok, "message": msg, "details": details})
    return out


@app.get("/api/tunnel")
def tunnel_status():
    return {"url": tunnel.state["url"]}


@app.get("/api/snapshots")
def snapshots(hours: int = 24):
    return {"snapshots": db.get_snapshots(hours=min(hours, 48))}


def _date_window(days=0, start="", end=""):
    """(lo, hi) broker-clock epoch seconds: the last `days` days, or the dates start..end
    (inclusive, YYYY-MM-DD; end defaults to today). Deal times are broker-stamped too."""
    now_srv = int(time.time() + (_broker_offset_h() or 0) * 3600)
    if start:
        try:
            lo = int(datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
            hi = (int(datetime.strptime(end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) + 86400
                  if end else now_srv + 3600)
        except ValueError:
            raise HTTPException(400, "dates must be YYYY-MM-DD")
        if hi <= lo:
            raise HTTPException(400, "the 'to' date is before the 'from' date")
        return lo, min(hi, now_srv + 3600)
    days = max(1, min(int(days or 7), 400))
    return now_srv - days * 86400, now_srv + 3600


def _bal_delta(d):
    return stats.deal_pnl(d) if d["type"] in stats.TRADE_DEAL_TYPES else d["profit"]


@app.get("/api/balance_curve")
def balance_curve(days: int = 7, start: str = "", end: str = ""):
    """Real balance over the last `days` (1W / 1M / 1Y / All), or over the dates start..end.

    Walked BACKWARDS from the current balance through every deal (trades with their
    commission/swap/fees, deposits, withdrawals and broker corrections), so it matches the
    account exactly instead of estimating. Times are broker-stamped, like the report."""
    acct = mt5c.account()
    if not acct:
        raise HTTPException(503, mt5c.last_error() or "MT5 not connected")
    lo, hi = _date_window(days, start, end)
    now_srv = int(time.time() + (_broker_offset_h() or 0) * 3600)
    deals = [d for d in (monitor.get_deals() or [])
             if d["type"] in stats.TRADE_DEAL_TYPES or d["type"] in stats.BALANCE_FLOW_TYPES]
    deals.sort(key=lambda d: (d["time"], d["ticket"]))
    bal = float(acct["balance"])
    pts, flows = [], []
    archived = 0.0
    run = bal
    for d in reversed(deals):             # newest first: balance AFTER this deal is `run`
        if d["time"] < lo:
            break
        delta = _bal_delta(d)
        if abs(delta) < 1e-9:
            continue
        if d["time"] < hi:
            arch = stats.is_archived_trades(d)          # old trades' net result: trading, not a flow
            is_flow = stats.is_money_flow(d)
            kind = ("archived trades" if arch else
                    ("deposit" if delta > 0 else "withdrawal") if d["type"] == stats.DEAL_TYPE_BALANCE else "adjustment")
            pts.append({"time": int(d["time"]), "value": round(run, 2),
                        "flow": round(delta, 2) if is_flow else None, "kind": kind if (is_flow or arch) else None,
                        "archived": round(delta, 2) if arch else None})
            if is_flow:
                flows.append({"time": int(d["time"]), "amount": round(delta, 2), "kind": kind,
                              "comment": d.get("comment") or ""})
            if arch:
                archived += delta
        run -= delta
    pts.reverse()
    start_bal = round(run, 2)
    # the window's end balance: today's, minus anything after `hi`
    end_bal = round(start_bal + sum(_bal_delta(d) for d in deals if lo <= d["time"] < hi), 2)
    trade_pnl = round(sum(-f["amount"] for f in flows) + (end_bal - start_bal), 2)   # includes archived trades
    return {"days": days, "from": lo, "to": min(hi, now_srv), "start": start_bal, "end": end_bal,
            "trade_pnl": trade_pnl, "archived_pnl": round(archived, 2),
            "flows": list(reversed(flows)), "points": pts}


@app.get("/api/symbol_days")
def symbol_days(days: int = 0, date: str = "", start: str = "", end: str = ""):
    """Win rate per (day, symbol) for the 3D chart, plus how far that symbol's market moved
    that day: open->close % and the high-low range %, from the broker's D1 bar."""
    now_srv = int(time.time() + (_broker_offset_h() or 0) * 3600)
    if date:
        try:
            lo = int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")
        hi, ndays = lo + 86400, 1
    else:
        lo, hi = _date_window(days, start, end)
    deals = sorted((d for d in (monitor.get_deals() or []) if d["type"] in stats.TRADE_DEAL_TYPES),
                   key=lambda d: (d["time"], d["ticket"]))
    cells = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0, "lots": 0.0})
    for v in stats.daily_buckets(deals).values():
        for c in v["closes"]:
            if lo <= c["time"] < hi:
                k = (stats._day(c["time"]).isoformat(), c["symbol"])
                cells[k]["trades"] += 1
                cells[k]["wins"] += c["pnl"] >= 0
                cells[k]["pnl"] += c["pnl"]
                cells[k]["lots"] += c["volume"]
    syms = sorted({s for _, s in cells}, key=lambda s: -sum(v["trades"] for (d, x), v in cells.items() if x == s))
    # each symbol's D1 bars, keyed by broker date (bar times are broker-stamped like deals)
    back = max(3, min(int((now_srv - lo) / 86400) + 4, 420))
    moves = {}
    for s in syms:
        bars = mt5c.rates(s, "D1", back) or []
        moves[s] = {stats._day(b["time"]).isoformat(): b for b in bars}
    out = []
    for (d, s), v in cells.items():
        b = moves.get(s, {}).get(d)
        mv = rg = None
        if b and b["open"]:
            mv = round((b["close"] - b["open"]) / b["open"] * 100, 3)
            rg = round((b["high"] - b["low"]) / b["open"] * 100, 3)
        out.append({"date": d, "symbol": s, "trades": v["trades"], "wins": v["wins"],
                    "win_rate": round(v["wins"] / v["trades"] * 100, 1), "pnl": round(v["pnl"], 2),
                    "lots": round(v["lots"], 2), "move_pct": mv, "range_pct": rg})
    return {"days": sorted({c["date"] for c in out}), "symbols": syms,
            "cells": sorted(out, key=lambda c: (c["date"], c["symbol"]))}


@app.get("/api/range_stats")
def range_stats(days: int = 0, date: str = "", start: str = "", end: str = ""):
    """Account statistics for one broker day (`date`=YYYY-MM-DD, the 1D view) or the last
    `days` days (1W / 1M / 1Y) -- the same window the equity curve above it draws."""
    acct = mt5c.account()
    if not acct:
        raise HTTPException(503, mt5c.last_error() or "MT5 not connected")
    deals = sorted((d for d in (monitor.get_deals() or [])
                    if d["type"] in stats.TRADE_DEAL_TYPES or d["type"] in stats.BALANCE_FLOW_TYPES),
                   key=lambda d: (d["time"], d["ticket"]))
    now_srv = int(time.time() + (_broker_offset_h() or 0) * 3600)
    if date:
        try:
            lo = int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")
        hi = lo + 86400
    else:
        lo, hi = _date_window(days, start, end)

    def delta(d):
        return _bal_delta(d)

    bal = float(acct["balance"])
    start = bal - sum(delta(d) for d in deals if d["time"] >= lo)
    end = bal - sum(delta(d) for d in deals if d["time"] >= hi)
    rng = [d for d in deals if lo <= d["time"] < hi]
    trd = [d for d in rng if d["type"] in stats.TRADE_DEAL_TYPES]
    flows = [d["profit"] for d in rng if d["type"] == stats.DEAL_TYPE_BALANCE]
    # trades the broker archived (one net correction): part of the trading result, no trade count
    archived = sum(d["profit"] for d in rng if stats.is_archived_trades(d))
    net = sum(stats.deal_pnl(d) for d in trd) + archived

    def path_dd(only):
        """Largest closed-trade drawdown of the trades `only` keeps (deposits/withdrawals and
        corrections don't count as losses), and that as % of the ACCOUNT BALANCE at the peak."""
        bal_now, run, peak, peak_bal, worst, worst_pct = start, 0.0, 0.0, start, 0.0, 0.0
        for d in rng:
            bal_now += delta(d)
            if d["type"] not in stats.TRADE_DEAL_TYPES or not only(d):
                continue
            run += stats.deal_pnl(d)
            if run >= peak:
                peak, peak_bal = run, bal_now
            elif run - peak < worst:
                worst = run - peak
                worst_pct = worst / peak_bal * 100 if peak_bal > 0 else 0.0
        return worst, worst_pct

    # per-trade results (entry costs allocated onto the close, like the journal)
    closes = sorted((c for v in stats.daily_buckets(deals).values() for c in v["closes"]
                     if lo <= c["time"] < hi), key=lambda c: c["time"])
    wins = [c["pnl"] for c in closes if c["pnl"] >= 0]
    losses = [c["pnl"] for c in closes if c["pnl"] < 0]
    gw, gl = sum(wins), sum(losses)

    # drawdown on the trading path only (deposits/withdrawals don't count as losses)
    dd, dd_pct = path_dd(lambda d: True)
    bot_dd, bot_dd_pct = path_dd(lambda d: d.get("magic"))           # magic 0 = placed by hand

    streak = {"w": 0, "l": 0}
    cur_w = cur_l = 0
    for c in closes:
        if c["pnl"] >= 0:
            cur_w, cur_l = cur_w + 1, 0
        else:
            cur_w, cur_l = 0, cur_l + 1
        streak["w"], streak["l"] = max(streak["w"], cur_w), max(streak["l"], cur_l)

    def side(s):
        xs = [c["pnl"] for c in closes if c["side"] == s]
        return {"trades": len(xs), "pnl": round(sum(xs), 2),
                "win_rate": round(sum(1 for x in xs if x >= 0) / len(xs) * 100, 1) if xs else None}

    by_day = defaultdict(float)
    for d in trd:
        by_day[stats._day(d["time"]).isoformat()] += stats.deal_pnl(d)
    by_sym = defaultdict(lambda: {"trades": 0, "pnl": 0.0, "wins": 0})
    for c in closes:
        s = by_sym[c["symbol"]]
        s["trades"] += 1
        s["pnl"] += c["pnl"]
        s["wins"] += c["pnl"] >= 0
    holds = [c["time"] - c["entry_time"] for c in closes if c.get("entry_time")]
    best_day = max(by_day.items(), key=lambda kv: kv[1], default=None)
    worst_day = min(by_day.items(), key=lambda kv: kv[1], default=None)
    n = len(closes)
    r2 = lambda v: round(v, 2)
    return {
        "from": lo, "to": hi, "start": r2(start), "end": r2(end),
        # return on what was in the account: start balance plus money deposited during the range
        "net": r2(net), "return_pct": (r2(net / (start + sum(f for f in flows if f > 0)) * 100)
                                       if start + sum(f for f in flows if f > 0) >= 1 else None),
        "deposits": r2(sum(f for f in flows if f > 0)), "withdrawals": r2(sum(f for f in flows if f < 0)),
        "trades": n, "wins": len(wins), "losses": len(losses),
        "win_rate": r2(len(wins) / n * 100) if n else None,
        "gross_win": r2(gw), "gross_loss": r2(gl),
        "profit_factor": r2(gw / -gl) if gl < 0 else None,
        "avg_win": r2(gw / len(wins)) if wins else None,
        "avg_loss": r2(gl / len(losses)) if losses else None,
        "payoff": r2((gw / len(wins)) / (-gl / len(losses))) if wins and losses else None,
        "expectancy": r2(sum(c["pnl"] for c in closes) / n) if n else None,
        "best_trade": r2(max(wins)) if wins else None, "worst_trade": r2(min(losses)) if losses else None,
        "max_dd": r2(dd), "max_dd_pct": r2(dd_pct), "archived_pnl": r2(archived),
        "bot_max_dd": r2(bot_dd), "bot_max_dd_pct": r2(bot_dd_pct),
        "bot_trades": sum(1 for c in closes if c.get("magic")),
        "win_streak": streak["w"], "loss_streak": streak["l"],
        "lots": r2(sum(c["volume"] for c in closes)),
        "commission": r2(sum(d["commission"] for d in trd)), "swap": r2(sum(d["swap"] for d in trd)),
        "fees": r2(sum(d["fee"] for d in trd)),
        "avg_hold_sec": int(sum(holds) / len(holds)) if holds else None,
        "long": side("buy"), "short": side("sell"),
        "trading_days": len(by_day), "green_days": sum(1 for v in by_day.values() if v >= 0),
        "red_days": sum(1 for v in by_day.values() if v < 0),
        "best_day": {"date": best_day[0], "pnl": r2(best_day[1])} if best_day else None,
        "worst_day": {"date": worst_day[0], "pnl": r2(worst_day[1])} if worst_day else None,
        "symbols": sorted(({"symbol": k, "trades": v["trades"], "pnl": r2(v["pnl"]),
                            "win_rate": r2(v["wins"] / v["trades"] * 100)} for k, v in by_sym.items()),
                          key=lambda s: -abs(s["pnl"]))[:8],
    }


# ---------------- calendar / journal / analytics ----------------

@app.get("/api/calendar")
def calendar(year: int = 0, month: int = 0):
    today = stats.server_today()
    year = year or today.year
    month = month or today.month
    if not (1 <= month <= 12 and 2000 <= year <= 2100):
        raise HTTPException(400, "bad year/month")
    days = stats.daily_buckets(monitor.get_deals())
    daily_goal = float(db.get_settings()["goals"].get("daily") or 0)
    return stats.month_calendar(days, year, month, daily_goal)


@app.get("/api/journal")
def journal(days_back: int = 30):
    days = stats.daily_buckets(monitor.get_deals())
    data = stats.journal(days, limit_days=max(1, min(days_back, 400)))   # 400 = "All" on the report
    risk_ref = float(db.get_settings()["risk"].get("max_loss_per_trade") or 0)
    try:
        # adds mfe/mae pips + R (cached in DB); stopless trades get a synthetic
        # R vs the max-loss-per-trade reference
        excursion.enrich_journal(data, risk_ref_usd=risk_ref)
    except Exception:
        pass
    off_h = _broker_offset_h()
    try:
        _tag_rule_closes(data, off_h)
    except Exception:
        pass
    tags = db.get_trade_tags()
    for d in data:
        for c in d["closes"]:
            c["tag"] = tags.get(c.get("position_id") or c.get("ticket"))
    # the whole-account picture for "All": trades the broker archived (net only), and money in/out
    all_deals = monitor.get_deals() or []
    archived = [{"time": d["time"], "pnl": round(d["profit"], 2), "comment": d.get("comment") or ""}
                for d in all_deals if stats.is_archived_trades(d)]
    dep = sum(d["profit"] for d in all_deals if d["type"] == stats.DEAL_TYPE_BALANCE and d["profit"] > 0)
    wd = sum(d["profit"] for d in all_deals if d["type"] == stats.DEAL_TYPE_BALANCE and d["profit"] < 0)
    acct = mt5c.account() or {}
    return {"days": data, "server_offset_h": off_h, "archived": archived,
            "lifetime": {"deposits": round(dep, 2), "withdrawals": round(wd, 2),
                         "balance": acct.get("balance"),
                         "first_deal": min((d["time"] for d in all_deals), default=None)}}


class TagReq(BaseModel):
    position_id: int
    tag: str = Field(default="", max_length=40)


@app.post("/api/trade_tag")
def trade_tag(req: TagReq):
    """Your own setup name for a closed trade (blank removes it)."""
    db.set_trade_tag(req.position_id, req.tag)
    return {"ok": True, "position_id": req.position_id, "tag": req.tag.strip()[:40] or None}


@app.get("/api/trade_tags")
def trade_tags():
    """Every tag name in use, most used first, for the picker."""
    from collections import Counter
    return {"tags": [t for t, _ in Counter(db.get_trade_tags().values()).most_common()]}


def _tag_rule_closes(days, off_h):
    """Older dashboard closes carry the generic 'risk-dash close' comment. If one
    landed within moments of a logged profit_target_hit, it was that rule."""
    if off_h is None:
        return
    hits = [e["ts"] for e in db.get_events(2000, type_="profit_target_hit")]
    if not hits:
        return
    for d in days:
        for c in d["closes"]:
            if "risk-dash close" not in (c.get("comment") or ""):
                continue
            real = c["time"] - off_h * 3600
            if any(-30 <= real - h <= 180 for h in hits):
                c["comment"] = "profit-target close"


_last_offset_h = {"v": None}


def _broker_offset_h():
    """Broker clock minus real UTC, in whole hours. Deal times are server-stamped,
    so the browser subtracts this to show them in the viewer's own timezone.
    Tries 24/7 symbols first; keeps the last good value when every feed is closed."""
    for sym in ("BTCUSD", "XAUUSD+", "XAUUSD", "NAS100.r"):
        try:
            c = mt5c.candle_clock(sym, "M1")
        except Exception:
            c = None
        if c and c.get("server_offset_h") is not None:
            _last_offset_h["v"] = c["server_offset_h"]
            break
    return _last_offset_h["v"]


@app.get("/api/score")
def score():
    deals = stats.fetch_deals(400)
    days = stats.daily_buckets(deals)
    acct = mt5c.account() or {}
    base = stats.deposit_baseline(deals, acct.get("balance", 0.0), db.get_settings())
    return stats.score(days, deals, base.get("baseline") or acct.get("balance") or 0.0,
                       current_balance=acct.get("balance") or 0.0)


@app.get("/api/analytics")
def analytics():
    days = stats.daily_buckets(monitor.get_deals())
    return stats.analytics(days)


# ---------------- settings ----------------

@app.get("/api/settings")
def get_settings():
    return db.get_settings()


@app.put("/api/settings")
async def put_settings(partial: dict):
    merged = db.save_settings(partial)
    db.log_event("settings_changed", "Settings updated", severity="info",
                 details=partial)
    return merged


# ---------------- trading ----------------

@app.get("/api/symbols")
def symbols(q: str = ""):
    return {"symbols": mt5c.search_symbols(q)}


def _broker_symbol(name):
    """Whatever THIS broker calls the thing the user typed.

    Gold is XAUUSD on FundingPips-Trial, XAUUSD+ on FundingPips-SIM1 and on
    Vantage, XAUUSDz on Exness. The user should not need to know which server
    the terminal happens to be on -- typing either spelling must work on both.
    """
    from . import market
    if mt5c.symbol_info(name) is not None:
        return name
    resolved = market.resolve_symbol(name)
    return resolved if resolved and mt5c.symbol_info(resolved) is not None else name


@app.get("/api/symbol/{name}")
def symbol(name: str):
    real = _broker_symbol(name)
    info = mt5c.symbol_info(real)
    if info is None:
        raise HTTPException(404, f"unknown symbol {name} — this broker has no "
                                 f"variant of it (checked {name} and its aliases)")
    info["requested"] = name
    info["resolved"] = real
    return info


@app.get("/api/suggest")
def trade_suggest(symbol: str, side: str = "buy"):
    if side not in ("buy", "sell"):
        raise HTTPException(400, "side must be buy or sell")
    account = mt5c.account()
    if account is None:
        raise HTTPException(503, mt5c.last_error() or "MT5 not connected")
    return suggest_mod.suggest(_broker_symbol(symbol), side, account, db.get_settings())


def _validate(req, account, positions, days, settings):
    """Personal risk rules first, then the rules that can end the account."""
    result = riskmod.validate_trade(req.symbol, req.side, req.lots, req.sl,
                                    req.tp, account, positions, days, settings)

    kstate = ks.state()
    if kstate["active"]:
        result["checks"].insert(0, {
            "rule": "killswitch", "status": "block",
            "message": (f"KILL SWITCH ACTIVE — "
                        f"{kstate['remaining_sec'] // 3600}h "
                        f"{kstate['remaining_sec'] % 3600 // 60}m remaining. "
                        "You locked yourself out of trading.")})

    nsettings = settings["news"]
    if nsettings.get("enabled") and nsettings.get("block_trades_in_blackout"):
        ffnews.feed.exclude_speeches = nsettings.get("exclude_speeches", True)
        ffnews.feed.min_impact = nsettings.get("min_impact", "High")
        b = ffnews.feed.blackout(int(nsettings.get("blackout_before_min") or 15),
                                 int(nsettings.get("blackout_after_min") or 15))
        if b["active"]:
            result["checks"].insert(0, {
                "rule": "news_blackout", "status": "block",
                "message": (f"News blackout: {b['event']} "
                            + (f"in {b['in_sec'] // 60}m {b['in_sec'] % 60}s."
                               if b["phase"] == "before"
                               else f"released {abs(b['in_sec']) // 60}m ago.")
                            + " Slippage through a stop around red-folder USD "
                              "data is a classic daily-limit breach.")})



    # recompute the verdict now that the account-killer rules have had their say
    if any(c["status"] == "block" for c in result["checks"]):
        result["verdict"] = "blocked"
    elif result["verdict"] == "safe" and \
            any(c["status"] == "warn" for c in result["checks"]):
        result["verdict"] = "warning"
    return result


@app.post("/api/trade/check")
def trade_check(req: TradeRequest):
    req.symbol = _broker_symbol(req.symbol)
    account, positions, days = _context()
    return _validate(req, account, positions, days, db.get_settings())


@app.post("/api/trade/execute")
def trade_execute(req: TradeRequest):
    with _trade_lock:
        return _trade_execute(req)


def _trade_execute(req: TradeRequest):
    req.symbol = _broker_symbol(req.symbol)
    account, positions, days = _context()
    settings = db.get_settings()
    result = _validate(req, account, positions, days, settings)
    if result["verdict"] == "blocked":
        blocks = [c["message"] for c in result["checks"] if c["status"] == "block"]
        db.log_event("blocked_trade",
                     f"BLOCKED {req.side.upper()} {req.lots} {req.symbol}: "
                     + " | ".join(blocks),
                     severity="danger", symbol=req.symbol,
                     details={"request": req.model_dump(), "checks": result["checks"]})
        db.bump_violation(stats.server_today().isoformat())
        return {"executed": False, "blocked": True, **result}

    ok, msg, details = mt5c.place_order(
        req.symbol, req.side, req.lots, sl=req.sl, tp=req.tp,
        magic=db.DASHBOARD_MAGIC, comment="risk-dash")
    db.log_event("trade_placed" if ok else "trade_failed",
                 f"{req.side.upper()} {req.lots} {req.symbol} "
                 f"SL={req.sl or '—'} TP={req.tp or '—'}: {msg}",
                 severity="info" if ok else "warning", symbol=req.symbol,
                 details={"request": req.model_dump(), "result": details,
                          "verdict": result["verdict"]})
    if ok:
        monitor.invalidate_deals()
    return {"executed": ok, "blocked": False, "message": msg,
            "order": details, **result}


# ---------------- events ----------------

@app.get("/api/events")
def events(limit: int = 200, type: str = None, severity: str = None):
    return {"events": db.get_events(limit=min(limit, 1000), type_=type,
                                    severity=severity)}


# ---------------- other accounts (each is its own track-only desk) ----------------
# accounts.json: [{"id": "2", "name": "Vantage #2", "port": 8814}]. The browser
# keeps using this one URL and login; /a/<id>/api/* and /a/<id>/ws are relayed
# to that account's desk on localhost.
import httpx  # noqa: E402

ACCOUNTS_FILE = ROOT / "accounts.json"


def _accounts_cfg():
    try:
        return json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return []


def _acct_port(aid):
    for a in _accounts_cfg():
        if str(a.get("id")) == str(aid):
            return int(a["port"])
    return None


class CopyRequest(BaseModel):
    enabled: bool
    max_lots: float = Field(default=2.0, gt=0, le=50)
    dry_run: bool = True
    source_id: str | None = None     # which desk (accounts.json id) to copy from


copier_mod.offset_fn = _broker_offset_h
intermarket.offset_fn = _broker_offset_h


@app.get("/api/copy")
def copy_state():
    cfg = db.get_settings().get("copy") or {}
    src, src_acct = copier_mod.fetch_source_full(cfg.get("source_id", "2"))
    sources = [{"id": str(a["id"]), "name": a.get("name") or f"Account {a['id']}"}
               for a in _accounts_cfg() if int(a.get("port", 0)) != PORT]
    return {"config": cfg, "source_online": src is not None, "sources": sources,
            "source_id": str(cfg.get("source_id", "2")),
            "source_account": copier_mod.source_label(src_acct),
            "source_login": (src_acct or {}).get("login"),
            "source_confirmed": bool(cfg.get("source_login")) and (src_acct or {}).get("login") == cfg.get("source_login"),
            "source_positions": len(src) if src is not None else None,
            "status": copier_mod.copier.last, "recent": copier_mod.recent(40)}


@app.post("/api/copy")
def copy_set(req: CopyRequest):
    if mt5c.READ_ONLY:
        raise HTTPException(403, "track-only desk")
    cur = db.get_settings().get("copy") or {}
    sid = str(req.source_id or cur.get("source_id", "2"))
    port = _acct_port(sid)
    if port is None:
        raise HTTPException(400, f"unknown source desk {sid}")
    if port == PORT:
        raise HTTPException(400, "a desk can't copy from itself")
    if sid != str(cur.get("source_id", "2")):
        # open copies belong to the OLD source: the new source doesn't list their tickets, so
        # they would be closed as "source closed". Don't allow the switch until they're done.
        n_open = sum(1 for r in copier_mod._rows().values() if r["status"] in ("open", "dryrun"))
        if n_open:
            raise HTTPException(409, f"{n_open} copied trade(s) from the current source are still open — "
                                     f"close them (or let them finish) before changing the source")
    if sid != str(cur.get("source_id", "2")) and cur.get("enabled") and req.enabled:
        # switching source while ON: same as turning it on fresh against the new source
        db.log_event("copy_source", f"Copy source changed: desk {cur.get('source_id', '2')} -> desk {sid}",
                     severity="warning")
    src_login = cur.get("source_login") if sid == str(cur.get("source_id", "2")) else None
    src_txt = str(src_login or "?")
    if req.enabled:
        guard = None if req.dry_run else riskmod.live_guard(mt5c.account())
        if guard:
            raise HTTPException(409, guard)
        acct = copier_mod.baseline(sid)
        if not acct:
            raise HTTPException(503, f"Can't read the source account (desk {sid}). Start its desk and make sure its MT5 terminal is open and logged in.")
        src_login = acct.get("login")          # turning copy ON confirms the source's CURRENT account
        src_txt = copier_mod.source_label(acct)
    db.save_settings({"copy": {"enabled": req.enabled, "source_id": sid, "max_lots": req.max_lots,
                               "dry_run": req.dry_run, "source_login": src_login,
                               "exit_delay_sec": cur.get("exit_delay_sec", 0),
                               "exit_min_profit": cur.get("exit_min_profit", 0),
                               "stop_margin_pct": cur.get("stop_margin_pct", copier_mod.DEFAULT_STOP_MARGIN_PCT)}})
    db.log_event("copy_toggle", f"Copy trading {'ON' if req.enabled else 'OFF'}"
                 f"{' (DRY-RUN, no orders)' if req.dry_run else ''} "
                 f"(source desk {sid} = account {src_txt}, cap {req.max_lots} lots)", severity="warning")
    return copy_state()


class CopyExitRequest(BaseModel):
    exit_delay_sec: float = Field(default=0, ge=0, le=900)
    exit_min_profit: float = Field(default=0, ge=0, le=100000)
    stop_margin_pct: float | None = Field(default=None, ge=0, le=2)
    max_lots: float | None = Field(default=None, gt=0, le=50)   # lot cap, changeable while copy is ON


@app.post("/api/copy/exit")
def copy_exit_set(req: CopyExitRequest):
    """Exit settings only: how long a losing copy may stay open after the source closes, and how
    much wider than the source's the copy's own stop sits."""
    if mt5c.READ_ONLY:
        raise HTTPException(403, "track-only desk")
    cur = db.get_settings().get("copy") or {}
    margin = req.stop_margin_pct if req.stop_margin_pct is not None else \
        cur.get("stop_margin_pct", copier_mod.DEFAULT_STOP_MARGIN_PCT)
    upd = {"exit_delay_sec": req.exit_delay_sec, "exit_min_profit": req.exit_min_profit,
           "stop_margin_pct": margin}
    if req.max_lots is not None and req.max_lots != cur.get("max_lots"):
        upd["max_lots"] = round(req.max_lots, 2)
        db.log_event("copy_max_lots", f"Copy lot cap: {cur.get('max_lots')} -> {upd['max_lots']} lots "
                     f"(applies to new copies)", severity="warning")
    db.save_settings({"copy": upd})
    db.log_event("copy_exit", (f"Copy exit delay: up to {req.exit_delay_sec:.0f}s for > {req.exit_min_profit:.2f} profit"
                               if req.exit_delay_sec else "Copy exit delay OFF: copies close with the source")
                 + f"; copy stops {margin}% wider than the source's", severity="info")
    copier_mod.copier._applied.clear()      # re-place open copies' stops with the new margin
    return copy_state()


@app.get("/api/whoami")
def whoami():
    a = mt5c.account_quick()
    if a is False:                       # MT5 busy right now: answer from the last known state
        return {"read_only": mt5c.READ_ONLY, "login": _who_last.get("login"),
                "server": _who_last.get("server"), "demo": _who_last.get("demo"), "port": PORT,
                "mt5": _who_last.get("mt5", True), "error": mt5c.last_error()}
    a = a or {}
    _who_last["mt5"] = bool(a)
    if a:
        _who_last.update(login=a.get("login"), server=a.get("server"), demo=a.get("is_demo"))
    last = a and {"login": a.get("login"), "server": a.get("server"), "demo": a.get("is_demo")} or _who_last
    # when the terminal is closed, keep reporting the last account it was on so the list label stays put
    return {"read_only": mt5c.READ_ONLY, "login": last.get("login"), "server": last.get("server"),
            "demo": last.get("demo"), "port": PORT, "mt5": bool(a), "error": mt5c.last_error()}


_who_last = {}


@app.get("/api/accounts")
async def accounts():
    """The same list on every desk (from accounts.json); `me` marks the desk serving this page."""
    cfg = _accounts_cfg()
    if not any(int(a.get("port", 0)) == PORT for a in cfg):
        cfg = [{"id": "self", "name": "This desk", "port": PORT}] + cfg
    out = []
    async with httpx.AsyncClient(timeout=3.0) as cli:
        async def peek(a):
            if int(a.get("port", 0)) == PORT:
                return None
            try:
                return (await cli.get(f"http://127.0.0.1:{int(a['port'])}/api/whoami")).json()
            except Exception:
                return None
        # every desk at once: on Windows a closed localhost port takes ~2 s to refuse, so asking one
        # by one made this list take ~15 s with six desks down (2026-11-29, running only Main)
        me, *peeks = await asyncio.gather(asyncio.to_thread(whoami),   # never wait on MT5 on the event loop
                                          *(peek(a) for a in cfg))
        for a, w in zip(cfg, peeks):
            row = {"id": str(a["id"]), "name": a.get("name") or f"Account {a['id']}",
                   "online": False, "read_only": True, "login": None, "me": False}
            if int(a.get("port", 0)) == PORT:
                w, row["me"] = me, True
            if w:
                # online = desk up AND its MT5 terminal connected; a closed terminal keeps the
                # desk's real read-only flag (it isn't "track-only", it's just offline)
                row.update(online=bool(w.get("mt5", True)), login=w.get("login"),
                           read_only=w.get("read_only", True), desk_up=True,
                           mt5_error=None if w.get("mt5", True) else w.get("error"))
                if w.get("login"):
                    # name the broker when the terminal is on something other than Vantage
                    broker = (w.get("server") or "").split("-")[0]
                    broker = (""  if not broker or broker.lower().startswith("vantage")
                              or broker.lower() in row["name"].lower() else f" · {broker}")
                    row["name"] = (f"{row['name']}{broker} ···{str(w['login'])[-4:]} · "
                                   f"{'DEMO' if w.get('demo') else 'REAL'}")
                    row["server"] = w.get("server")
            out.append(row)
    return out


_SETUP_KEYS = ("time", "entry_time", "symbol", "side", "volume", "pnl", "magic", "position_id", "ticket",
               "setup", "copy_of", "tag", "reason", "comment", "price", "entry_price")


@app.get("/api/setups/all")
async def setups_all():
    """Every online account's closed trades (all history) in one list, for "Which setups make money"
    across accounts. A desk whose terminal is closed is listed but never woken. A Copy Trade copy
    ("copy:<source ticket>") takes its source trade's setup, so a copied signal groups with it."""
    accts = await accounts()
    ports = {str(a["id"]): int(a["port"]) for a in _accounts_cfg()}

    async def one(cli, a):
        row = {"id": a["id"], "name": a["name"], "ok": False, "trades": 0}
        if not a.get("online"):
            row["error"] = a.get("mt5_error") or "desk not running"
            return row, []
        try:
            if a.get("me"):
                j = await asyncio.to_thread(journal, 400)
            else:
                j = (await cli.get(f"http://127.0.0.1:{ports[a['id']]}/api/journal?days_back=400")).json()
        except Exception as e:  # noqa: BLE001
            row["error"] = f"couldn't read its trades ({type(e).__name__})"
            return row, []
        raw = [c for d in j.get("days", []) for c in d.get("closes", [])]
        closes = [{**{k: c.get(k) for k in _SETUP_KEYS}, "acct": a["name"], "acct_id": a["id"]} for c in raw]
        # cent accounts (Exness USC) book P&L in cents: put every account in dollars before adding them up
        try:
            if a.get("me"):
                cur = ((await asyncio.to_thread(mt5c.account)) or {}).get("currency")
            else:
                cur = ((await cli.get(f"http://127.0.0.1:{ports[a['id']]}/api/overview")).json()
                       .get("account") or {}).get("currency")
        except Exception:  # noqa: BLE001
            cur = None
        cent = (cur or "").upper() in ("USC", "USX")
        if cent:
            for c in closes:
                c["pnl"] = round((c["pnl"] or 0) / 100, 4)
        # a desk still running the version before setups were read can't name them until it restarts
        row.update(ok=True, trades=len(closes), old=bool(raw) and all("setup" not in c for c in raw),
                   currency=cur, cent=cent)
        return row, closes

    async with httpx.AsyncClient(timeout=60.0) as cli:
        res = await asyncio.gather(*(one(cli, a) for a in accts))
    rows, closes = [r for r, _ in res], [c for _, cs in res for c in cs]
    src = {c["position_id"]: (c["setup"], c["acct"]) for c in closes if c.get("setup") and c.get("position_id")}
    for c in closes:
        if not c.get("setup") and c.get("copy_of") in src:
            c["setup"], c["copied_from"] = src[c["copy_of"]]
    return {"accounts": rows, "closes": closes}


@app.post("/api/terminal/open")
def terminal_open():
    r = mt5c.launch_terminal()
    if r.get("ok") and not r.get("already"):
        db.log_event("terminal", "MT5 terminal opened from the dashboard", severity="info")
    return r


class AddAccountRequest(BaseModel):
    broker: str
    name: str = ""
    read_only: bool = True


@app.get("/api/accounts/brokers")
def accounts_brokers():
    """Brokers whose MT5 terminal is installed here, for "+ Add account"."""
    from . import addaccount
    return {"brokers": list(addaccount.templates()), "kit": addaccount.KIT_MODE}


@app.post("/api/accounts/add")
def accounts_add(req: AddAccountRequest):
    """New account = its own portable terminal copy + a monitor-only desk (backend/addaccount.py)."""
    from . import addaccount
    if mt5c.READ_ONLY:
        raise HTTPException(403, "This desk is track-only, so it can't change the account list.")
    try:
        r = addaccount.add(req.broker, req.name, req.read_only)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"Couldn't copy the {req.broker} terminal: {e}")
    db.log_event("account_added", f"Account desk added: {r['name']} ({r['broker']})"
                 + (f" on :{r['port']}" if r.get("port") else "")
                 + (", monitor-only" if r["read_only"] else ", trading allowed (no real money)"),
                 severity="warning", details=r)
    return r


async def _remove_blocker(a):
    """Why this account can't be removed right now (something copies from it), or None."""
    cfg = db.get_settings().get("copy") or {}
    if cfg.get("enabled") and str(cfg.get("source_id")) == str(a["id"]):
        return "Copy Trade on this desk copies from it. Turn Copy Trade off (or pick another source) first."
    if FUTURES_PORT:
        try:
            async with httpx.AsyncClient(timeout=3) as cli:
                st = (await cli.get(f"http://127.0.0.1:{FUTURES_PORT}/api/state")).json().get("settings") or {}
            if st.get("enabled") and int(st.get("source_port") or 0) == int(a["port"]):
                return "The Futures Desk copies from it. Turn the Futures Desk off (or pick another source) first."
        except Exception:  # noqa: BLE001 -- Futures Desk not running: nothing copies from it there
            pass
    return None


@app.get("/api/accounts/removable")
async def accounts_removable():
    """Accounts "- Remove an account" can take out: every one except the desk serving this page."""
    from . import addaccount
    out = []
    for a in _accounts_cfg():
        if int(a.get("port", 0)) == PORT:
            continue
        info = await asyncio.to_thread(addaccount.desk_info, a)
        out.append({"id": str(a["id"]), "name": a.get("name") or f"Account {a['id']}", "port": int(a["port"]),
                    "terminal": info["terminal"], "terminal_copy": info["terminal_copy"],
                    "terminal_mb": info["terminal_mb"], "has_data": bool(info["data"]),
                    "blocked": await _remove_blocker(a)})
    return {"accounts": out, "read_only": mt5c.READ_ONLY}


class RemoveAccountRequest(BaseModel):
    delete_terminal: bool = False


@app.post("/api/accounts/{aid}/remove")
async def accounts_remove(aid: str, req: RemoveAccountRequest):
    """Stop a desk and take it out of the list (backend/addaccount.py). Its journal/data is kept."""
    from . import addaccount
    if mt5c.READ_ONLY:
        raise HTTPException(403, "This desk is track-only, so it can't change the account list.")
    a = next((x for x in _accounts_cfg() if str(x.get("id")) == aid), None)
    if a is None:
        raise HTTPException(404, "That account is not in the list any more. Reload the page.")
    why = await _remove_blocker(a)
    if why:
        raise HTTPException(409, why)
    try:
        r = await asyncio.to_thread(addaccount.remove, aid, req.delete_terminal, PORT)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"Couldn't finish removing it: {e}")
    db.log_event("account_removed", f"Account desk removed: {r['name']} (:{r['port']})"
                 + ("; its MT5 terminal copy deleted" if r["terminal_deleted"] else "")
                 + f"; its journal/data kept in {r['archive']}", severity="warning", details=r)
    return r


@app.post("/api/accounts/{aid}/open-terminal")
async def account_open_terminal(aid: str):
    """Open the MT5 terminal belonging to any desk in the list (its own desk launches it)."""
    port = PORT if aid == "self" else _acct_port(aid)
    if port is None:
        raise HTTPException(404, "unknown account")
    if port == PORT:
        return terminal_open()
    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            return (await cli.post(f"http://127.0.0.1:{port}/api/terminal/open")).json()
    except httpx.HTTPError:
        raise HTTPException(503, "That account's desk isn't running, so it can't open its terminal. "
                                 "Start its .bat first.")


@app.post("/api/accounts/{aid}/start-desk")
async def account_start_desk(aid: str):
    """'Start desk' on the page: start another account's desk (its own start_*.bat, in a minimised
    window like start_all_desks.bat), so running only this desk is enough to reach the others."""
    from . import addaccount
    a = next((x for x in _accounts_cfg() if str(x.get("id")) == str(aid)), None)
    if not a:
        raise HTTPException(404, "unknown account")
    port, name = int(a["port"]), a.get("name") or f"Account {aid}"
    if port == PORT:
        return {"ok": True, "already": True, "msg": "This desk is the one serving this page."}
    try:
        r = await asyncio.to_thread(addaccount.start_desk, port, name)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    if not r.get("already"):
        db.log_event("desk_started", f"{name} desk started from the dashboard ({r.get('bat')})", severity="info")
    return r


@app.post("/api/futures/start-desk")
async def futures_start_desk():
    """'Start the Futures Desk' on its not-running page."""
    from . import addaccount
    if not FUTURES_PORT:
        raise HTTPException(404, "The Futures Desk is not installed on this computer")
    try:
        r = await asyncio.to_thread(addaccount.start_futures_desk, FUTURES_PORT)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    if not r.get("already"):
        db.log_event("desk_started", "Futures Desk started from the dashboard", severity="info")
    return r


@app.api_route("/a/{aid}/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def account_proxy(aid: str, rest: str, request: Request):
    port = _acct_port(aid)
    if port is None:
        raise HTTPException(404, "unknown account")
    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.request(request.method, f"http://127.0.0.1:{port}/api/{rest}",
                                  params=request.query_params, content=await request.body(),
                                  headers={"content-type": request.headers.get("content-type", "application/json")})
    except httpx.HTTPError:
        raise HTTPException(503, "That account's desk is not running (start_vantage2.bat)")
    return Response(r.content, status_code=r.status_code,
                    media_type=r.headers.get("content-type", "application/json"))


# The Futures Desk (NinjaTrader copier, its own app on 127.0.0.1:8821) through THIS desk's address,
# so the tunnel link + sign-in reach it from any computer or phone: <desk>/futures/. The access gate
# above already requires the dashboard password for every remote request here. Its page uses
# relative paths, so the same files work on :8821 directly.
FUTURES_PORT = int(os.environ.get("FUTURES_DESK_PORT", "8821"))
FUTURES_DOWN = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Futures Desk</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#0a0d13;
color:#e8ebf2;font-family:system-ui,sans-serif"><div style="max-width:420px;padding:24px;text-align:center">
<h2 style="margin:0 0 8px">Futures Desk is not running</h2><p style="color:#8b93a6">Start it here: it opens in its own
minimised window on the PC, like <b>start_all_desks.bat</b> does. Copying stays as you left it (ON or OFF), and a source
trade opened while it was down is not chased.</p>
<p><button id="go" style="background:#4f8cff;color:#fff;border:0;border-radius:8px;padding:9px 18px;font:inherit;
cursor:pointer">&#9654; Start the Futures Desk</button></p><p id="msg" style="color:#8b93a6;min-height:1.4em"></p>
<p><a href="/" style="color:#4f8cff">&larr; Back to the desk</a></p></div>
<script>
const b = document.getElementById("go"), m = document.getElementById("msg");
b.onclick = async () => {
  b.disabled = true; b.textContent = "Starting…";
  try {
    const r = await fetch("/api/futures/start-desk", { method: "POST" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || r.statusText);
    m.textContent = j.msg || "Starting…";
    for (let i = 0; i < 25; i++) {
      await new Promise((res) => setTimeout(res, 2000));
      const s = await fetch("api/state").catch(() => null);
      if (s && s.ok) { location.reload(); return; }
    }
    m.textContent = "It hasn't answered after 50 s: check its window on the PC.";
  } catch (e) { m.textContent = "Couldn't start it: " + e.message; }
  b.disabled = false; b.textContent = "▶ Retry";
};
</script></body>"""


@app.get("/futures")
def futures_slash():
    return RedirectResponse("/futures/", status_code=307)     # the trailing slash makes relative paths work


@app.api_route("/futures/{rest:path}", methods=["GET", "POST"])
async def futures_proxy(rest: str, request: Request):
    if not FUTURES_PORT:      # FUTURES_DESK_PORT=0: this install has no Futures Desk (the page hides its link)
        raise HTTPException(404, "The Futures Desk is not installed on this computer")
    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.request(request.method, f"http://127.0.0.1:{FUTURES_PORT}/{rest}",
                                  params=request.query_params, content=await request.body(),
                                  headers={"content-type": request.headers.get("content-type", "application/json")})
    except httpx.HTTPError:
        if rest.startswith("api/"):
            raise HTTPException(503, "The Futures Desk is not running (start_futures_desk.bat)")
        return HTMLResponse(FUTURES_DOWN, status_code=503, headers={"Cache-Control": "no-store"})
    return Response(r.content, status_code=r.status_code,
                    media_type=r.headers.get("content-type", "application/octet-stream"),
                    headers={"Cache-Control": "no-cache"})


@app.websocket("/a/{aid}/ws")
async def account_ws(websocket: WebSocket, aid: str):
    if not _is_local(websocket.headers.get("host")) \
            and not _session_ok(websocket.cookies.get("dash_session", "")):
        await websocket.close(code=4401)
        return
    port = _acct_port(aid)
    if port is None:
        await websocket.close(code=4404)
        return
    await websocket.accept()
    import websockets
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws") as up:
            async for msg in up:
                await websocket.send_text(msg)
    except Exception:
        pass
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


# ---------------- websocket ----------------

@app.websocket("/ws")
async def ws(websocket: WebSocket):
    if not _is_local(websocket.headers.get("host")) \
            and not _session_ok(websocket.cookies.get("dash_session", "")):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    try:
        while True:
            await websocket.send_text(json.dumps(monitor.latest))
            await asyncio.sleep(monitor.poll_seconds)
    except (WebSocketDisconnect, RuntimeError):
        pass


# ---------------- static frontend ----------------

app.mount("/static", StaticFiles(directory=str(FRONTEND)), name="static")

# new token every server start → every module URL changes → browsers always
# fetch fresh JS/CSS after a restart, no hard-refresh needed
BUILD_TOKEN = str(int(datetime.now().timestamp()))


def _build_token():
    """Startup time + newest frontend file mtime: the token changes whenever a
    page file is edited, so a phone or tunnel that cached the old CSS/JS under
    the old URL is forced to fetch the new one without a server restart."""
    try:
        newest = max(p.stat().st_mtime for p in FRONTEND.rglob("*") if p.is_file())
    except ValueError:
        newest = 0
    return f"{BUILD_TOKEN}-{int(newest)}"


@app.get("/")
def index():
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    resp = HTMLResponse(html.replace("__BUILD__", _build_token()))
    resp.headers["Cache-Control"] = "no-store"     # the page itself is never cached
    return resp


