"""How price actually moved after a calendar release, and whether it was tradable.

For one release time: the price just BEFORE it (close of the minute before), the move 1 / 5 / 15 / 60
minutes later and the hour's high/low, from this broker's own M1 bars.

"Tradable" is judged the way you could really have traded it: you SEE the number, so the entry is the
close of the release minute (one minute after), not the pre-release price. From there, over the next
hour, for each direction: the best move in your favour (MFE) and the worst move against you BEFORE that
best point (MAE). RR = MFE / MAE. Within a bar the worse case is assumed (against first). Hindsight on
real bars, not a backtest: news spreads widen and fills slip, which this does not model.

Broker bar times run on the broker's clock (UTC+2 winter / UTC+3 summer, following US daylight saving),
so a release that happened before a clock change needs that change undone.
"""
import threading
import time
from datetime import datetime, timedelta, timezone

from . import market
from . import mt5_client as mt5c

offset_fn = None                  # main.py: broker clock minus UTC, in hours, as of now
_cache = {}                       # (symbol, ts) -> result, only for windows that are complete
_sym = {}                         # generic name -> this broker's symbol (or None)
_lock = threading.Lock()
WINDOW = 3600
PIP = {"XAUUSD": 1.0}             # gold in $; FX in pips below
MIN_MOVE = {"XAUUSD": 3.0}        # $3 on gold / 10 pips on FX before a move is worth calling tradable
MIN_RISK = {"XAUUSD": 0.5}        # floor on the risk side (about the news spread): RR is not infinite


def _us_dst(ts):
    """True if US daylight saving is on at ts (2nd Sunday of March 07:00 UTC .. 1st Sunday of Nov 06:00 UTC)."""
    y = datetime.fromtimestamp(ts, timezone.utc).year

    def nth_sunday(month, n):
        d = datetime(y, month, 1, tzinfo=timezone.utc)
        d += timedelta(days=(6 - d.weekday()) % 7)
        return d + timedelta(days=7 * (n - 1))
    start = nth_sunday(3, 2) + timedelta(hours=7)
    end = nth_sunday(11, 1) + timedelta(hours=6)
    return start.timestamp() <= ts < end.timestamp()


def offset_at(ts):
    """Broker clock offset (hours) at a past moment: today's offset, corrected for a DST change since."""
    now_off = offset_fn() if offset_fn else None
    if now_off is None:
        return None
    return now_off + (int(_us_dst(ts)) - int(_us_dst(time.time())))


def symbol_for(name):
    if name not in _sym:
        cand = market.resolve_symbol(name)
        _sym[name] = cand if cand and mt5c.rates(cand, "M1", 2) else None
    return _sym[name]


def pip_of(name):
    if name in PIP:
        return PIP[name]
    return 0.01 if name.endswith("JPY") else 0.0001


def _excursion(entry, bars, up, floor):
    mfe, mae, mae_at_best, best_t = 0.0, 0.0, 0.0, None
    for b in bars:
        adverse = (entry - b["low"]) if up else (b["high"] - entry)
        fav = (b["high"] - entry) if up else (entry - b["low"])
        mae = max(mae, adverse)                    # against first, inside the same bar
        if fav > mfe:
            mfe, mae_at_best, best_t = fav, mae, b["t"]
    risk = max(mae_at_best, floor)
    return {"mfe": round(mfe, 5), "mae": round(mae_at_best, 5), "rr": round(mfe / risk, 2) if mfe > 0 else 0.0,
            "best_min": round((best_t - bars[0]["t"]) / 60) + 1 if best_t is not None else None}


def move(name, ts):
    """name: generic symbol ("XAUUSD", "EURUSD"); ts: release time, real UTC epoch seconds."""
    ts = int(ts) // 60 * 60
    now = time.time()
    if ts > now - 60:
        return None
    sym = symbol_for(name)
    if not sym:
        return {"error": f"{name} is not on this broker"}
    key = (sym, ts)
    with _lock:
        if key in _cache:
            return _cache[key]
    off = offset_at(ts)
    if off is None:
        return {"error": "broker clock unknown (MT5 not connected?)"}
    sh = off * 3600
    raw = mt5c.rates_range(sym, "M1", ts + sh - 600, ts + sh + WINDOW)
    if not raw:
        return {"error": "no price history for that time (MT5 keeps only recent 1-minute bars)"}
    bars = [dict(b, t=b["time"] - sh) for b in raw]
    pre = [b for b in bars if b["t"] < ts]
    post = [b for b in bars if ts <= b["t"] < ts + WINDOW]
    if not pre or not post or post[0]["t"] > ts + 120:
        return {"error": "market closed at that time"}
    before = pre[-1]["close"]

    def after(k):                                  # price k minutes after the release
        got = [b for b in post if b["t"] < ts + k * 60]
        return got[-1]["close"] if got and post[-1]["t"] >= ts + (k - 1) * 60 else None
    pip = pip_of(name)
    floor = MIN_RISK.get(name, pip * 1.0)
    entry = post[0]["close"]                       # you see the number, then enter: end of the release minute
    rest = post[1:]
    res = {"symbol": sym, "pip": pip, "min_move": MIN_MOVE.get(name, pip * 10), "before": before,
           "entry": entry, "first_min": round(entry - before, 5),
           "moves": {str(k): (round(after(k) - before, 5) if after(k) is not None else None) for k in (1, 5, 15, 60)},
           "high": max(b["high"] for b in post), "low": min(b["low"] for b in post),
           "up": _excursion(entry, rest, True, floor) if rest else None,
           "down": _excursion(entry, rest, False, floor) if rest else None,
           "complete": post[-1]["t"] >= ts + WINDOW - 120 or now > ts + WINDOW + 600}
    if res["complete"]:
        with _lock:
            _cache[key] = res
            if len(_cache) > 2000:
                _cache.clear()
    return res


PAIR = {"EUR": "EURUSD", "GBP": "GBPUSD", "AUD": "AUDUSD", "NZD": "NZDUSD", "CAD": "USDCAD", "JPY": "USDJPY",
        "CHF": "USDCHF", "CNY": "USDCNH"}


def instrument(cur):
    """One instrument per event: gold for US news, the currency's USD pair for the rest."""
    cur = (cur or "").upper()
    return "XAUUSD" if cur == "USD" else PAIR.get(cur)


def for_events(events):
    """[{id, ts, currency}] -> {id: {"name": "XAUUSD" | "EURUSD" ..., "move": {...}}}"""
    out = {}
    for e in events[:80]:
        name = instrument(e.get("currency"))
        if not name:
            continue
        try:
            m = move(name, e["ts"])
        except Exception as x:  # noqa: BLE001
            m = {"error": str(x)}
        if m is not None:
            out[str(e.get("id"))] = {"name": name, "move": m}
    return out
