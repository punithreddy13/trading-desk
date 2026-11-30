"""Thread-safe wrapper around the MetaTrader5 python package.

Attaches to the already-running, already-logged-in Exness terminal by default
(no credentials needed). Optional login via env vars for headless setups:
    MT5_TERMINAL_PATH, MT5_LOGIN, MT5_PASSWORD, MT5_SERVER
Credentials only ever live in .env / process env — never in the frontend.

All MT5 calls are serialized behind one lock; the package is not guaranteed
safe under concurrent calls from FastAPI worker threads + the monitor loop.
"""
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import MetaTrader5 as mt5

# bots/manual entries encode a virtual stop in the order comment as "[sl 4175.042]"
_SL_COMMENT_RE = re.compile(r"\[sl\s+([\d.]+)\]", re.I)


def sl_from_comment(comment):
    """Stop price parsed from a '[sl <price>]' comment, or 0.0."""
    if comment:
        m = _SL_COMMENT_RE.search(comment)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                pass
    return 0.0

_lock = threading.RLock()

# Track-only desk (DESK_READ_ONLY=1): the single choke point every order passes
# through. Returning None makes each caller report "order_send returned None",
# so a read-only account cannot trade no matter what calls in.
READ_ONLY = os.environ.get("DESK_READ_ONLY", "").strip().lower() in ("1", "true", "yes")


def _order_send(req):
    if READ_ONLY:
        return None
    return mt5.order_send(req)
_connected = False
_last_error = None

TRADE_MODES = {0: "demo", 1: "contest", 2: "real"}


# mt5.initialize(path=...) STARTS the terminal if it isn't running, so closing a terminal
# used to make it pop straight back up. By default the desk now only attaches to a terminal
# that is already open; if you close it, the desk goes offline until you open it again.
# Set MT5_AUTOLAUNCH=1 to get the old relaunch behaviour back.
AUTOLAUNCH = os.environ.get("MT5_AUTOLAUNCH", "").strip().lower() in ("1", "true", "yes")
_run_cache = {"at": 0.0, "up": False}


def _terminal_pids(path):
    """PIDs of running terminal64.exe processes started from exactly `path` (no cache).
    None if it can't be determined."""
    want = os.path.normcase(os.path.abspath(path))
    try:
        import psutil
        return {p.pid for p in psutil.process_iter(["name", "exe"])
                if (p.info.get("name") or "").lower() == "terminal64.exe" and p.info.get("exe")
                and os.path.normcase(os.path.abspath(p.info["exe"])) == want}
    except Exception:
        return None


def _terminal_running(path, fresh=False):
    now = time.time()
    if not fresh and now - _run_cache["at"] < 3.0:
        return _run_cache["up"]
    pids = _terminal_pids(path)
    up = True if pids is None else bool(pids)   # can't tell -> behave as before
    _run_cache.update(at=now, up=up)
    return up


# Closing MT5 takes a few seconds: the process is still alive while it shuts down. If the desk
# reconnects in that window, mt5.initialize(path) finds no terminal to talk to and STARTS A NEW
# ONE -- that's the "I closed it and it came back". So when the connection drops, remember the
# terminal's PID(s) and don't touch MT5 again until those processes are gone (or 30 s pass for a
# hung terminal); then look again from scratch.
_lost = {"at": 0.0, "pids": set()}
LOST_MAX_WAIT = 30.0
LOST_SETTLE = 2.5


def _has_visible_window(pids):
    """True if any of these processes still has a visible top-level window. A terminal being
    CLOSED loses its window at once; one switching ACCOUNTS keeps it."""
    if not pids:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []
        cb_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in pids:
                    found.append(hwnd)
                    return False
            return True
        user32.EnumWindows(cb_t(cb), 0)
        return bool(found)
    except Exception:
        return False


def _closing_grace():
    """True while a terminal we just lost is (probably) still shutting down."""
    if not _lost["at"]:
        return False
    age = time.time() - _lost["at"]
    path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
    alive = (_lost["pids"] & (_terminal_pids(path) or set())) if path else set()
    if age < LOST_SETTLE:
        return True
    # still running WITH its window = account switch / reconnect, not a close: go reconnect
    if alive and age < LOST_MAX_WAIT and not _has_visible_window(alive):
        return True
    _lost.update(at=0.0, pids=set())
    _run_cache["at"] = 0.0
    return False


def launch_terminal():
    """Start this desk's own MT5 terminal (the 'Open terminal' button). Only ever the
    MT5_TERMINAL_PATH this desk was started with — nothing from the request is executed."""
    import subprocess
    path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
    if not path:
        return {"ok": False, "msg": "This desk has no MT5_TERMINAL_PATH set."}
    _run_cache["at"] = 0.0
    if _terminal_running(path):
        return {"ok": True, "msg": "Terminal is already open.", "already": True}
    if not os.path.isfile(path):
        return {"ok": False, "msg": f"Terminal not found: {path}"}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 1                                   # SW_SHOWNORMAL: visible even from a hidden desk
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP   # survives a desk restart
    # MT5_PORTABLE=1: the terminal keeps its data (login, charts) inside its own folder
    args = [path] + (["/portable"] if os.environ.get("MT5_PORTABLE", "").strip() in ("1", "true", "yes") else [])
    subprocess.Popen(args, cwd=os.path.dirname(path), startupinfo=si, creationflags=flags,
                     close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    _run_cache["at"] = 0.0
    _retry_at["t"] = 0.0                     # connect as soon as it's up, no back-off
    _lost.update(at=0.0, pids=set())
    return {"ok": True, "msg": "Terminal starting — the desk reconnects once it's logged in."}


def terminal_closed():
    """True when this desk is pinned to a terminal that isn't running (and won't be relaunched)."""
    path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
    return bool(path) and not AUTOLAUNCH and not _terminal_running(path)


def _do_initialize():
    global _last_error
    kwargs = {}
    path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
    # fresh look right before initialize: a stale "running" would let it launch a terminal
    if path and not AUTOLAUNCH and not _terminal_running(path, fresh=True):
        _last_error = "MT5 terminal is closed — desk offline (open the terminal to reconnect)"
        return False
    if path:
        kwargs["path"] = path
        # a /portable terminal must be attached as portable, or MT5 starts a second, non-portable copy
        if os.environ.get("MT5_PORTABLE", "").strip() in ("1", "true", "yes"):
            kwargs["portable"] = True
    # default is 60 s: a terminal that is closing or still starting would freeze the desk that long
    kwargs["timeout"] = 8000
    login = os.environ.get("MT5_LOGIN", "").strip()
    if login:
        kwargs["login"] = int(login)
        kwargs["password"] = os.environ.get("MT5_PASSWORD", "")
        kwargs["server"] = os.environ.get("MT5_SERVER", "")
    return mt5.initialize(**kwargs)


def connect():
    global _connected, _last_error
    with _lock:
        if _connected and mt5.account_info() is not None:
            return True
        if _connected and not AUTOLAUNCH:
            # just lost the terminal -- most likely it's being closed. Note which process it
            # was and stay hands-off until it has exited (see _closing_grace).
            _connected = False
            try:
                mt5.shutdown()
            except Exception:
                pass
            path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
            _lost.update(at=time.time(), pids=(_terminal_pids(path) or set()) if path else set())
            _last_error = "MT5 terminal disconnected — waiting for it to finish closing"
            return False
        _connected = False
        if not AUTOLAUNCH and _closing_grace():
            return False
        if time.time() < _retry_at["t"]:           # failed a moment ago: don't block again yet
            return False
        if not _do_initialize():
            if not terminal_closed():
                _last_error = f"mt5.initialize failed: {mt5.last_error()}"
            _retry_at["t"] = time.time() + 5.0
            return False
        if mt5.account_info() is None:
            _last_error = f"no account logged in: {mt5.last_error()}"
            mt5.shutdown()
            return False
        _connected = True
        _last_error = None
        return True


_retry_at = {"t": 0.0}


def account_quick(wait=1.0):
    """account() for status checks: gives up (returns False) instead of queueing behind a
    long MT5 call, so 'who are you' never hangs the desk."""
    if not _lock.acquire(timeout=wait):
        return False
    try:
        return account()
    finally:
        _lock.release()


def last_error():
    return _last_error


def is_connected():
    with _lock:
        return _connected and mt5.account_info() is not None


def account():
    with _lock:
        if not connect():
            return None
        ai = mt5.account_info()
        if ai is None:
            return None
        return {
            "login": ai.login,
            "server": ai.server,
            "name": ai.name,
            "currency": ai.currency,
            "leverage": ai.leverage,
            "trade_mode": TRADE_MODES.get(ai.trade_mode, str(ai.trade_mode)),
            "is_demo": ai.trade_mode == 0,
            "balance": ai.balance,
            "equity": ai.equity,
            "margin": ai.margin,
            "free_margin": ai.margin_free,
            "margin_level": ai.margin_level,
            "floating_pnl": ai.profit,
        }


_pip_cache = {}
_initial_sl_cache = {}


def _pip_size(symbol):
    """Pip size by retail convention.

    Metals use ONE POINT (the last quoted decimal): gold quoted to 2 decimals
    gives a 0.01 pip worth $1 per 100oz lot. That is what MT5 itself implies
    and what mainstream pip calculators use. The alternative "big pip" of 0.1
    also circulates, and mixing the two produces answers 10x apart — so this
    stays on the convention every external calculator will agree with.

    FX keeps the classic 10x point (0.0001, or 0.01 on JPY crosses), and
    indices/crypto use 1.0 whole units.
    """
    ps = _pip_cache.get(symbol)
    if ps:
        return ps
    info = mt5.symbol_info(symbol)
    if info is None or info.point <= 0:
        return None
    name = symbol.upper()
    if name.startswith(("XAU", "XAG", "XPT", "XPD")):
        ps = info.point
    elif info.digits >= 3:
        ps = info.point * 10
    else:
        ps = 1.0
    _pip_cache[symbol] = ps
    return ps


def _initial_sl(position_ticket):
    """SL from the order that OPENED the position — the ORIGINAL risk, so a
    trailed stop doesn't inflate the running R. Reads the entry order's broker
    SL, falling back to a '[sl <price>]' in the entry order's comment (bots
    track a virtual stop there). 0.0 if neither is present."""
    if position_ticket in _initial_sl_cache:
        return _initial_sl_cache[position_ticket]
    sl = 0.0
    orders = mt5.history_orders_get(position=position_ticket) or []
    if orders:
        entry = min(orders, key=lambda o: o.time_setup)
        # 1) broker SL on the opening order — the reliable original risk
        sl = entry.sl or 0.0
        # 2) some bots set no broker SL but tag "[sl <price>]" on a stop order
        #    placed AT ENTRY. Only orders within a few seconds of entry count —
        #    later "[sl ...]" comments are trailed/breakeven closes, NOT the
        #    original risk (using them inflates R to nonsense).
        if not sl:
            t0 = entry.time_setup
            for o in orders:
                if abs(o.time_setup - t0) <= 10:
                    s = sl_from_comment(o.comment)
                    if s:
                        sl = s
                        break
    _initial_sl_cache[position_ticket] = sl
    if len(_initial_sl_cache) > 2000:
        _initial_sl_cache.clear()
    return sl


def positions():
    """Open positions, or None on fetch failure (callers must not treat a
    transient error as 'no positions' — that lifts risk locks)."""
    with _lock:
        if not connect():
            return None
        raw = mt5.positions_get()
        if raw is None:
            return None
        out = []
        for p in raw:
            pip = _pip_size(p.symbol)
            run = (p.price_current - p.price_open
                   if p.type == mt5.POSITION_TYPE_BUY
                   else p.price_open - p.price_current)
            base_sl = _initial_sl(p.ticket) or p.sl or sl_from_comment(p.comment) or 0.0
            risk_dist = abs(p.price_open - base_sl) if base_sl else 0.0
            out.append({
                "pips": round(run / pip, 1) if pip else None,
                "rr": round(run / risk_dist, 2) if risk_dist > 0 else None,
                "ticket": p.ticket,
                "symbol": p.symbol,
                "side": "buy" if p.type == mt5.POSITION_TYPE_BUY else "sell",
                "volume": p.volume,
                "price_open": p.price_open,
                "price_current": p.price_current,
                "sl": p.sl,
                "tp": p.tp,
                "swap": p.swap,
                "profit": p.profit,
                "magic": p.magic,
                "comment": p.comment,
                "time": p.time,
            })
        return out


def deals(since: datetime, until: datetime = None):
    """Closed/balance deals in [since, until], or None on fetch failure.
    Times padded to dodge server-tz skew."""
    until = until or datetime.now() + timedelta(days=1)
    with _lock:
        if not connect():
            return None
        raw = mt5.history_deals_get(since - timedelta(days=1), until + timedelta(days=1))
        if raw is None:
            return None
        out = []
        for d in raw:
            out.append({
                "ticket": d.ticket,
                "order": d.order,
                "time": d.time,
                "type": d.type,          # 0 buy, 1 sell, 2 balance
                "entry": d.entry,        # 0 in, 1 out, 2 inout, 3 out_by
                "magic": d.magic,
                "position_id": d.position_id,
                "volume": d.volume,
                "price": d.price,
                "commission": d.commission,
                "swap": d.swap,
                "profit": d.profit,
                "fee": d.fee,
                "symbol": d.symbol,
                "comment": d.comment,
                # DEAL_REASON_*: 0 client, 1 mobile, 2 web, 3 expert, 4 sl, 5 tp, 6 stop-out
                "reason": getattr(d, "reason", None),
            })
        return out


def symbol_info(symbol):
    with _lock:
        if not connect():
            return None
        info = mt5.symbol_info(symbol)
        if info is None:
            return None
        if not info.visible:
            mt5.symbol_select(symbol, True)
            info = mt5.symbol_info(symbol)
            if info is None:
                return None
        tick = mt5.symbol_info_tick(symbol)
        return {
            "symbol": info.name,
            "description": info.description,
            "digits": info.digits,
            "point": info.point,
            "tick_size": info.trade_tick_size,
            "tick_value": info.trade_tick_value,
            "contract_size": info.trade_contract_size,
            "volume_min": info.volume_min,
            "volume_max": info.volume_max,
            "volume_step": info.volume_step,
            "bid": tick.bid if tick else None,
            "ask": tick.ask if tick else None,
            "spread": (tick.ask - tick.bid) if tick else None,
            "currency_profit": info.currency_profit,
            "currency_base": info.currency_base,
            "currency_margin": info.currency_margin,
            "pip_size": _pip_size(symbol),
            "stops_level": info.trade_stops_level,
            # swap is quoted per lot per night, in units set by swap_mode
            "swap_long": info.swap_long,
            "swap_short": info.swap_short,
            "swap_mode": info.swap_mode,
            "swap_rollover3days": info.swap_rollover3days,
        }


TIMEFRAMES = {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
              "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
              "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4, "D1": mt5.TIMEFRAME_D1,
              "W1": mt5.TIMEFRAME_W1, "MN1": mt5.TIMEFRAME_MN1}


def rates(symbol, timeframe="M5", count=80):
    """Recent OHLC bars oldest-first, or None on failure."""
    with _lock:
        if not connect():
            return None
        if not mt5.symbol_select(symbol, True):
            return None
        raw = mt5.copy_rates_from_pos(
            symbol, TIMEFRAMES.get(timeframe, mt5.TIMEFRAME_M5), 0, count)
        if raw is None:
            return None
        return [{"time": int(r["time"]), "open": float(r["open"]),
                 "high": float(r["high"]), "low": float(r["low"]),
                 "close": float(r["close"]),
                 "volume": int(r["tick_volume"]),
                 "real_volume": int(r["real_volume"])} for r in raw]


def rates_range(symbol, timeframe, server_from, server_to):
    """Bars whose (broker-clock) open time is in [server_from, server_to], oldest first, or None."""
    from datetime import datetime, timezone
    with _lock:
        if not connect():
            return None
        if not mt5.symbol_select(symbol, True):
            return None
        raw = mt5.copy_rates_range(symbol, TIMEFRAMES.get(timeframe, mt5.TIMEFRAME_M1),
                                   datetime.fromtimestamp(server_from, timezone.utc),
                                   datetime.fromtimestamp(server_to, timezone.utc))
        if raw is None:
            return None
        return [{"time": int(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
                 "low": float(r["low"]), "close": float(r["close"])} for r in raw]



# MT5 bar boundaries follow the BROKER's clock, not UTC and not yours. This
# server runs UTC+3, so its H4 candles close at 01:00/05:00/09:00/13:00/17:00/
# 21:00 UTC -- a countdown built from local time would be three hours wrong.
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800,
              "H1": 3600, "H4": 14400, "D1": 86400}

MIN_SERVER_OFFSET_H = -12
MAX_SERVER_OFFSET_H = 14


def candle_clock(symbol, timeframe="H4"):
    """Seconds until the current `timeframe` candle closes.

    Computed as (open_of_forming_bar + period) - last_tick_time. BOTH are
    server-stamped, so the broker's UTC offset cancels out exactly and nothing
    has to be guessed or hardcoded.

    Returns stale=True when the last tick is too old for that subtraction to
    mean anything -- over a weekend the tick freezes at Friday's close and the
    arithmetic would otherwise produce a confident, wrong countdown.
    """
    period = TF_SECONDS.get(timeframe.upper())
    if not period:
        return None
    with _lock:
        if not connect():
            return None
        tf = TIMEFRAMES.get(timeframe.upper())
        if tf is None:
            return None
        try:
            bars = mt5.copy_rates_from_pos(symbol, tf, 0, 2)
            tick = mt5.symbol_info_tick(symbol)
        except Exception:
            return None
    if bars is None or not len(bars) or tick is None or not tick.time:
        return None

    bar_open = int(bars[-1]["time"])          # server stamp, forming bar
    now_srv = int(tick.time)                  # server stamp, last tick
    remaining = (bar_open + period) - now_srv

    # Plausibility gate, same shape as the PO3 bot's: if the tick is nowhere
    # near wall-clock now, the feed is closed and this number is meaningless.
    off_h = round((now_srv - time.time()) / 3600.0)
    stale = (off_h < MIN_SERVER_OFFSET_H or off_h > MAX_SERVER_OFFSET_H
             or remaining < 0 or remaining > period)

    return {
        "timeframe": timeframe.upper(),
        "symbol": symbol,
        "period_sec": period,
        "closes_in_sec": None if stale else int(remaining),
        # a TRUE epoch the browser can tick against, derived from the local
        # clock plus the remaining seconds rather than from the server stamp
        "closes_at": None if stale else time.time() + remaining,
        "bar_open_server": bar_open,
        "server_offset_h": None if stale else off_h,
        "stale": stale,
    }



# ---- the broker's clock ------------------------------------------------------
_SERVER_OFFSET_H = None          # last PLAUSIBLE (server - wallclock) in hours
_CLOCK_SYMBOL = None


def server_now():
    """Epoch-style server stamp for 'now' -- the same encoding MT5 uses on
    deals, bars and ticks, so dates derived from it line up with theirs.

    Live market: the newest tick IS server-now. Closed market: the tick is
    stale (Friday's close on a Sunday), so use wall-clock plus the offset last
    seen while the feed was live. Never seen one: UTC, which on this broker is
    3h off and only matters between 21:00 and 00:00 UTC."""
    global _SERVER_OFFSET_H, _CLOCK_SYMBOL
    now = time.time()
    with _lock:
        if connect():
            try:
                if _CLOCK_SYMBOL is None:
                    # any gold or EURUSD variant this broker lists -- XAUUSD,
                    # XAUUSD+, XAUUSDz, XAUUSD.p, XAUUSD.crp ... a fixed list
                    # missed Pipstone's ".p" and the clock fell back to UTC
                    names = [x.name for x in (mt5.symbols_get() or [])]
                    for stem in ("XAUUSD", "EURUSD"):
                        hits = [n for n in names
                                if "".join(ch for ch in n.upper() if ch.isalnum()).startswith(stem)]
                        if hits:
                            _CLOCK_SYMBOL = sorted(hits, key=len)[0]
                            mt5.symbol_select(_CLOCK_SYMBOL, True)
                            break
                if _CLOCK_SYMBOL:
                    t = mt5.symbol_info_tick(_CLOCK_SYMBOL)
                    if t and t.time:
                        off = round((t.time - now) / 3600.0)
                        if -12 <= off <= 14:
                            _SERVER_OFFSET_H = off
                            return int(t.time)
            except Exception:
                pass
    return int(now + (_SERVER_OFFSET_H or 0) * 3600)


def server_now_date():
    from datetime import datetime as _dt, timezone as _tz
    return _dt.fromtimestamp(server_now(), _tz.utc).date()


def rates_range(symbol, timeframe, start_ts, end_ts):
    """OHLC bars whose time is in [start_ts, end_ts] (epoch secs), or None.

    Fetches a widened window with tz-aware UTC datetimes (dodges broker-tz
    offset in copy_rates_range) and filters back to the exact epoch range,
    including the bar that CONTAINS start_ts."""
    with _lock:
        if not connect():
            return None
        if not mt5.symbol_select(symbol, True):
            return None
        d_from = datetime.fromtimestamp(start_ts - 6 * 3600, tz=timezone.utc)
        d_to = datetime.fromtimestamp(end_ts + 6 * 3600, tz=timezone.utc)
        raw = mt5.copy_rates_range(
            symbol, TIMEFRAMES.get(timeframe, mt5.TIMEFRAME_M1), d_from, d_to)
        if raw is None:
            return None
        out = []
        for r in raw:
            t = int(r["time"])
            if t < start_ts - 60 or t > end_ts:  # -60: include entry's bar
                continue
            out.append({"time": t, "high": float(r["high"]),
                        "low": float(r["low"]), "close": float(r["close"])})
        return out


def pip_size(symbol):
    """Public pip size (locked). See _pip_size for the convention."""
    with _lock:
        if not connect():
            return None
        return _pip_size(symbol)


def initial_sl(position_id):
    """Public: original SL of a (open or closed) position, 0.0 if none. Locked."""
    with _lock:
        if not connect():
            return 0.0
        return _initial_sl(position_id)


def calc_profit(symbol, side, lots, entry, exit_price):
    """What the SERVER says this move is worth. Authoritative.

    Do not compute money from trade_tick_value. FundingPips-SIM1 reports
    XAUUSD trade_tick_value = 0.01 when the real figure is 1.00 (100 oz x 0.01
    tick), so the tick formula understates gold risk by 100x — in the direction
    that reads "safe" right before a breach. order_calc_profit asks the server
    the same question it will answer when the stop actually fills.
    """
    with _lock:
        if not connect():
            return None
        action = mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
        try:
            return mt5.order_calc_profit(action, symbol, lots, entry, exit_price)
        except Exception:
            return None


def contract_check(symbol):
    """Cross-examine the broker's tick specs against order_calc_profit.

    Returns {symbol, agrees, server, formula, ratio} or None. A disagreement
    means any money figure derived from trade_tick_value for this symbol is
    wrong by `ratio` — which is how a 'risking $10' order actually risks $1,000.
    """
    with _lock:
        if not connect():
            return None
        info = mt5.symbol_info(symbol)
        if info is None:
            return None
        if not info.visible:
            mt5.symbol_select(symbol, True)
            info = mt5.symbol_info(symbol)
        tick = mt5.symbol_info_tick(symbol)
        if not tick or not tick.ask or info.trade_tick_size <= 0:
            return None
        dist = info.trade_tick_size * 100
        server = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, symbol, 1.0,
                                       tick.ask, tick.ask - dist)
        if server is None:
            return None
        server = abs(server)
        formula = (dist / info.trade_tick_size) * info.trade_tick_value
    agrees = formula > 0 and abs(server - formula) <= max(0.02, server * 0.01)
    return {"symbol": symbol, "agrees": agrees,
            "server": round(server, 4), "formula": round(formula, 4),
            "ratio": round(server / formula, 2) if formula else None,
            "contract_size": info.trade_contract_size,
            "tick_size": info.trade_tick_size,
            "tick_value": info.trade_tick_value}


_pipdollar_cache = {}


def pip_dollar(symbol):
    """USD per 1 pip per 1.00 lot for this symbol, or None."""
    if symbol in _pipdollar_cache:
        return _pipdollar_cache[symbol]
    with _lock:
        if not connect():
            return None
        info = mt5.symbol_info(symbol)
        if info is None or info.trade_tick_size <= 0:
            return None
        pip = _pip_size(symbol)
        if not pip:
            return None
        tick = mt5.symbol_info_tick(symbol)
        val = None
        if tick and tick.ask:
            # ask the server directly; fall back to the tick formula only if it
            # refuses (unknown symbol, market closed with no price, etc.)
            p = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY, symbol, 1.0,
                                      tick.ask, tick.ask + pip)
            if p:
                val = abs(p)
        if val is None:
            val = (info.trade_tick_value / info.trade_tick_size) * pip
    _pipdollar_cache[symbol] = val
    return val


_symbols_cache = {"at": 0.0, "names": []}


def all_symbol_names(ttl=300):
    """Every symbol the broker lists, cached — used to resolve currency pairs."""
    now = time.time()
    if _symbols_cache["names"] and now - _symbols_cache["at"] < ttl:
        return _symbols_cache["names"]
    with _lock:
        if not connect():
            return _symbols_cache["names"]
        syms = mt5.symbols_get()
        names = [s.name for s in syms] if syms else []
    if names:
        _symbols_cache.update(at=now, names=names)
    return _symbols_cache["names"]


def broker_variants(cands):
    """This broker's decorated names for any of `cands`, best first: exact spelling, then a
    short suffix (USOILc / US500c / USTECc on an Exness cent account, NAS100.r on Vantage)."""
    clean = lambda s: re.sub(r"[^A-Z0-9]", "", s.upper())
    names = all_symbol_names() or []
    out = []
    for want in (clean(c) for c in cands):
        hits = [n for n in names if clean(n) == want] + sorted(
            (n for n in names if clean(n).startswith(want) and 0 < len(clean(n)) - len(want) <= 3), key=len)
        out += [n for n in hits if n not in out]
    return out


def resolve_pair(base, quote):
    """Broker symbol names meaning BASE/QUOTE, best match first.

    Brokers decorate names — XAUUSD+ on Vantage, XAUUSDz on Exness, EURUSD.m
    elsewhere — so a calculator that hardcodes 'EURUSD' finds nothing on half
    the accounts this dashboard connects to.
    """
    target = f"{base}{quote}".upper()
    exact, prefixed = [], []
    for n in all_symbol_names():
        u = re.sub(r"[^A-Z0-9]", "", n.upper())
        if u == target:
            exact.append(n)
        elif u.startswith(target):
            prefixed.append(n)
    # among decorated variants prefer the SHORTEST name -- the one closest to
    # the generic spelling. On a broker listing XAUUSD.p and XAUUSD.pro,
    # symbols_get() order is arbitrary and would otherwise decide.
    return exact + sorted(prefixed, key=len)


def search_symbols(query, limit=20):
    with _lock:
        if not connect():
            return []
        q = (query or "").upper()
        out = []
        for s in (mt5.symbols_get() or []):
            if q in s.name.upper():
                out.append({"symbol": s.name, "description": s.description})
                if len(out) >= limit:
                    break
        return out


def calc_margin(symbol, side, lots, price):
    with _lock:
        if not connect():
            return None
        action = mt5.ORDER_TYPE_BUY if side == "buy" else mt5.ORDER_TYPE_SELL
        return mt5.order_calc_margin(action, symbol, lots, price)


def _filling_mode(symbol):
    info = mt5.symbol_info(symbol)
    fm = info.filling_mode if info else 0
    if fm & 1:
        return mt5.ORDER_FILLING_FOK
    if fm & 2:
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN


def place_order(symbol, side, lots, sl=0.0, tp=0.0, magic=0, comment="risk-dash"):
    """Market order. Returns (ok, message, details)."""
    with _lock:
        if not connect():
            return False, "MT5 not connected", None
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return False, f"no tick data for {symbol}", None
        is_buy = side == "buy"
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(lots),
            "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
            "price": tick.ask if is_buy else tick.bid,
            "sl": float(sl or 0.0),
            "tp": float(tp or 0.0),
            "deviation": 30,
            "magic": magic,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": _filling_mode(symbol),
        }
        res = _order_send(req)
        if res is None:
            return False, f"order_send returned None: {mt5.last_error()}", None
        if res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
            return False, f"broker rejected (retcode {res.retcode}): {res.comment}", {
                "retcode": res.retcode, "comment": res.comment}
        partial = res.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL
        return True, "partially filled" if partial else "filled", {
            "order": res.order, "deal": res.deal, "price": res.price,
            "volume": res.volume, "retcode": res.retcode, "partial": partial}


def close_position(ticket, comment="risk-dash close"):
    """Close a position by ticket at market. Returns (ok, message, details)."""
    with _lock:
        if not connect():
            return False, "MT5 not connected", None
        pos_list = mt5.positions_get(ticket=ticket)
        if not pos_list:
            return False, f"position {ticket} not found (already closed?)", None
        p = pos_list[0]
        tick = mt5.symbol_info_tick(p.symbol)
        if tick is None:
            return False, f"no tick data for {p.symbol}", None
        closing_buy = p.type == mt5.POSITION_TYPE_SELL
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": p.symbol,
            "volume": p.volume,
            "type": mt5.ORDER_TYPE_BUY if closing_buy else mt5.ORDER_TYPE_SELL,
            "position": p.ticket,
            "price": tick.ask if closing_buy else tick.bid,
            "deviation": 30,
            "magic": p.magic,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": _filling_mode(p.symbol),
        }
        res = _order_send(req)
        if res is None:
            return False, f"order_send returned None: {mt5.last_error()}", None
        if res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
            return False, f"broker rejected (retcode {res.retcode}): {res.comment}", {
                "retcode": res.retcode, "comment": res.comment}
        partial = res.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL
        return True, "partially closed" if partial else "closed", {
            "deal": res.deal, "price": res.price,
            "profit_at_close": p.profit, "partial": partial}


def close_partial(ticket, lots):
    """Close part of a position. Returns (ok, message, details).

    Volume is snapped DOWN to the broker's lot step and refused if what's left
    behind would be under the minimum — brokers reject those, and a scale-out
    that silently no-ops is worse than one that never ran.
    """
    with _lock:
        if not connect():
            return False, "MT5 not connected", None
        pos_list = mt5.positions_get(ticket=ticket)
        if not pos_list:
            return False, f"position {ticket} not found (already closed?)", None
        p = pos_list[0]
        info = mt5.symbol_info(p.symbol)
        if info is None:
            return False, f"no symbol info for {p.symbol}", None
        step = info.volume_step or 0.01
        vol = round(int(float(lots) / step) * step, 8)
        if vol < info.volume_min:
            return False, (f"partial of {lots} rounds to {vol}, under the "
                           f"{info.volume_min} minimum for {p.symbol}"), None
        if vol >= p.volume:
            return close_position(ticket)
        remainder = round(p.volume - vol, 8)
        if remainder < info.volume_min:
            return False, (f"closing {vol} would leave {remainder}, under the "
                           f"{info.volume_min} minimum — closing in full instead"), None
        tick = mt5.symbol_info_tick(p.symbol)
        if tick is None:
            return False, f"no tick data for {p.symbol}", None
        closing_buy = p.type == mt5.POSITION_TYPE_SELL
        res = _order_send({
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": p.symbol,
            "volume": vol,
            "type": mt5.ORDER_TYPE_BUY if closing_buy else mt5.ORDER_TYPE_SELL,
            "position": p.ticket,
            "price": tick.ask if closing_buy else tick.bid,
            "deviation": 30,
            "magic": p.magic,
            "comment": "prop-desk partial",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": _filling_mode(p.symbol),
        })
        if res is None:
            return False, f"order_send returned None: {mt5.last_error()}", None
        if res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
            return False, f"broker rejected (retcode {res.retcode}): {res.comment}", {
                "retcode": res.retcode, "comment": res.comment}
        return True, f"closed {vol} of {p.volume}", {
            "deal": res.deal, "price": res.price, "closed": vol,
            "remaining": remainder}


def modify_sltp(ticket, sl=None, tp=None):
    """Move a position's stop and/or target. None leaves that leg untouched.

    Refuses a stop on the wrong side of the current price: the broker would
    reject it anyway (retcode 10016), and on a funded account an "invalid
    stops" loop that silently keeps failing is how a trade ends up unprotected.
    """
    with _lock:
        if not connect():
            return False, "MT5 not connected", None
        pos_list = mt5.positions_get(ticket=ticket)
        if not pos_list:
            return False, f"position {ticket} not found", None
        p = pos_list[0]
        info = mt5.symbol_info(p.symbol)
        tick = mt5.symbol_info_tick(p.symbol)
        if info is None or tick is None:
            return False, f"no market data for {p.symbol}", None
        digits = info.digits
        new_sl = round(float(sl), digits) if sl is not None else p.sl
        new_tp = round(float(tp), digits) if tp is not None else p.tp
        is_buy = p.type == mt5.POSITION_TYPE_BUY
        px = tick.bid if is_buy else tick.ask

        if new_sl:
            if is_buy and new_sl >= px:
                return False, f"stop {new_sl} is at/above the bid {px} for a buy", None
            if not is_buy and new_sl <= px:
                return False, f"stop {new_sl} is at/below the ask {px} for a sell", None
        # broker's minimum stop distance, in points
        stop_level = (info.trade_stops_level or 0) * info.point
        if new_sl and stop_level and abs(px - new_sl) < stop_level:
            return False, (f"stop {new_sl} is inside the broker's "
                           f"{stop_level:.{digits}f} minimum distance from {px}"), None

        if abs((new_sl or 0) - (p.sl or 0)) < info.point / 2 \
                and abs((new_tp or 0) - (p.tp or 0)) < info.point / 2:
            return True, "already set", {"sl": p.sl, "tp": p.tp, "noop": True}

        res = _order_send({
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": p.symbol,
            "position": p.ticket,
            "sl": float(new_sl or 0.0),
            "tp": float(new_tp or 0.0),
            "magic": p.magic,
        })
        if res is None:
            return False, f"order_send returned None: {mt5.last_error()}", None
        if res.retcode != mt5.TRADE_RETCODE_DONE:
            return False, f"broker rejected (retcode {res.retcode}): {res.comment}", {
                "retcode": res.retcode, "comment": res.comment}
        return True, "stops updated", {"sl": new_sl, "tp": new_tp,
                                       "prev_sl": p.sl, "prev_tp": p.tp}
