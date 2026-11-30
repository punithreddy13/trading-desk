"""Day-change % for the four index/crypto/gold symbols shown beside the top bar.

Change is the current price against the previous daily close, like the Chg% column
on a TradingView watchlist. Broker names differ (XAUUSD+, NAS100.r, US500 ...), so each
label tries a list of likely names and remembers the first one that has data.
"""
import time

from . import mt5_client as mt5c
from . import synthdxy

WATCH = [
    ("NAS100", ["NAS100", "NAS100.r", "US100", "USTEC", "NDX100", "USTECH"]),
    ("BTC", ["BTCUSD", "BTCUSD.r", "BTCUSDm", "BTCUSDz"]),
    ("XAU", ["XAUUSD+", "XAUUSD", "XAUUSDz", "XAUUSDm", "GOLD"]),
    ("DXY", ["USDX.r", "USDX", "DXY"]),
    ("OIL", ["USOUSD", "CL-OIL", "USOIL", "WTI", "XTIUSD", "USOIL.r"]),
    ("SPX500", ["SP500.r", "SPX500", "SPX500.r", "US500", "US500.r", "SP500"]),
]
TTL = 2.0

_resolved = {}
_cache = {"at": 0.0, "rows": []}


def _chg(sym, tf):
    """% move of the current bar's close against the previous bar's close."""
    bars = synthdxy.get_rates(sym, tf, 3)
    if not bars or len(bars) < 2 or not bars[-2]["close"]:
        return None, None
    prev, cur = bars[-2]["close"], bars[-1]["close"]
    return cur, round((cur - prev) / prev * 100, 2)


def _daily(sym):
    price, day = _chg(sym, "D1")
    if day is None:
        return None
    return {"symbol": sym, "price": price, "chg_pct": day,
            "wk_pct": _chg(sym, "W1")[1], "mo_pct": _chg(sym, "MN1")[1]}


def _find(label, cands):
    if label in _resolved:
        r = _daily(_resolved[label])
        if r:
            return r
        _resolved.pop(label, None)
    for c in cands:
        r = _daily(c)
        if r:
            _resolved[label] = c
            return r
    if label == "DXY" and synthdxy.available():        # no dollar index on this broker
        r = _daily(synthdxy.TOKEN)
        if r:
            _resolved[label] = synthdxy.TOKEN
            return r
    # decorated names: USOILc / US500c / USTECc on Exness cent, ...
    for name in mt5c.broker_variants(cands):
        if name in cands:
            continue
        r = _daily(name)
        if r:
            _resolved[label] = name
            return r
    return None


def snapshot():
    now = time.time()
    if now - _cache["at"] < TTL and _cache["rows"]:
        return _cache["rows"]
    rows = []
    for label, cands in WATCH:
        try:
            r = _find(label, cands)
        except Exception:
            r = None
        rows.append({"label": label, **(r or {"symbol": None, "price": None, "chg_pct": None})})
    _cache.update(at=now, rows=rows)
    return rows
