"""Synthetic US Dollar Index for brokers that don't list DXY (e.g. BlueGuardian).

ICE's published formula:
    DXY = 50.14348112 * EURUSD^-0.576 * USDJPY^0.136 * GBPUSD^-0.119
                      * USDCAD^0.091 * USDSEK^0.042 * USDCHF^0.036
Many prop brokers have no USDSEK, so the Swedish krona (4.2% of the index) is folded
into the euro, which it tracks closely: USDSEK ~= EURSEK / EURUSD with EURSEK held at
a typical level. Percent moves and correlations come out essentially identical to the
real index; the absolute level can sit a few tenths away, which nothing here depends on.
"""
from . import mt5_client as mt5c

TOKEN = "SYNTH:DXY"
EURSEK = 11.0
WEIGHTS = {"EURUSD": -0.576 - 0.042, "USDJPY": 0.136, "GBPUSD": -0.119, "USDCAD": 0.091, "USDCHF": 0.036}
CONST = 50.14348112 * EURSEK ** 0.042

_names = {}


def _resolve(pair):
    if pair in _names:
        return _names[pair]
    found = None
    if mt5c.rates(pair, "M1", 2):
        found = pair
    else:
        for n in mt5c.all_symbol_names() or []:
            clean = "".join(ch for ch in n.upper() if ch.isalnum())
            if clean.startswith(pair) and len(clean) <= len(pair) + 2 and mt5c.rates(n, "M1", 2):
                found = n
                break
    _names[pair] = found
    return found


def available():
    return all(_resolve(p) for p in WEIGHTS)


def rates(tf="M1", count=150):
    """Synthetic OHLC bars (oldest first) aligned on the bar times all five pairs share."""
    series = {}
    for pair in WEIGHTS:
        sym = _resolve(pair)
        if not sym:
            return None
        bars = mt5c.rates(sym, tf, count)
        if not bars:
            return None
        series[pair] = {b["time"]: b for b in bars}
    times = sorted(set.intersection(*(set(s) for s in series.values())))
    out = []
    for t in times:
        o = c = CONST
        for pair, w in WEIGHTS.items():
            b = series[pair][t]
            o *= b["open"] ** w
            c *= b["close"] ** w
        out.append({"time": t, "open": o, "high": max(o, c), "low": min(o, c), "close": c,
                    "volume": 0, "real_volume": 0})
    return out or None


def get_rates(sym, tf, count):
    """Drop-in for mt5c.rates that also understands the synthetic token."""
    if sym == TOKEN:
        return rates(tf, count)
    return mt5c.rates(sym, tf, count)
