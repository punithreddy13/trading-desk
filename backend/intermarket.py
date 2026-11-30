"""Intermarket watch: DXY, Oil and Gold, and the pairs that should move opposite.

Reads 1-minute bars (all three are stamped by the same broker, so bars line up by time)
and produces
  * per-symbol 15m / 60m change and the move since the last market OPEN,
  * rolling correlation of 1-minute returns (last 60 bars) for DXY-Gold and Oil-Gold,
  * alerts: DXY turning bearish/bullish (incl. at the open), and DXY/Oil moving
    OPPOSITE to Gold while their correlation is negative.
Alerts are returned as monitor warnings, so they ride the existing banner + sound + voice.
"""
import math
import time

from . import database as db
from . import market
from . import mt5_client as mt5c
from . import synthdxy

TTL = 5.0
DEFAULTS = {"enabled": True, "dxy_pct": 0.10, "gold_pct": 0.15, "oil_pct": 0.40, "corr": -0.20,
            "nas_pct": 0.30, "nas5_pct": 0.20, "nas_open_pct": 0.40, "nas_corr": 0.20}
CANDS = {
    "DXY": ["USDX.r", "USDX", "DXY", "DX.r"],
    "OIL": ["USOUSD", "CL-OIL", "USOIL", "XTIUSD", "WTI", "USOIL.r"],
    "GOLD": None,
    "NAS": ["NAS100.r", "NAS100", "US100", "USTEC"],
}
BARS = 150
GAP_SEC = 30 * 60          # a hole this long between M1 bars = the market was shut and re-opened

offset_fn = None           # broker clock offset in hours, set by main
_resolved = {}
_cache = {"at": 0.0, "out": None}
_active = set()


def _sym(label):
    if label in _resolved:
        return _resolved[label]
    cands = CANDS[label] or [market.resolve_symbol("XAUUSD") or "XAUUSD"]
    for c in cands:
        if mt5c.rates(c, "M1", 3):
            _resolved[label] = c
            return c
    for c in mt5c.broker_variants(cands):          # USOILc / USTECc on Exness cent ...
        if c not in cands and mt5c.rates(c, "M1", 3):
            _resolved[label] = c
            return c
    if label == "DXY" and synthdxy.available():        # broker has no dollar index: build one
        _resolved[label] = synthdxy.TOKEN
        return synthdxy.TOKEN
    return None


def _pct(a, b):
    return (a - b) / b * 100.0 if b else None


def _metrics(bars):
    """Change figures from M1 bars (oldest first)."""
    c = [b["close"] for b in bars]
    last_t = bars[-1]["time"]
    age = None
    try:
        off = offset_fn() if offset_fn else None
        if off is not None:
            age = time.time() - (last_t - off * 3600)
    except Exception:
        age = None
    out = {"price": c[-1], "chg5": _pct(c[-1], c[-6]) if len(c) > 6 else None,
           "chg15": _pct(c[-1], c[-16]) if len(c) > 16 else None,
           "chg60": _pct(c[-1], c[-61]) if len(c) > 61 else None,
           "age": age, "stale": age is not None and age > 300,
           "since_open": None, "open_gap": None, "open_ago": None}
    for i in range(len(bars) - 1, 0, -1):          # most recent re-open inside the window
        if bars[i]["time"] - bars[i - 1]["time"] > GAP_SEC:
            out["open_gap"] = _pct(bars[i]["open"], bars[i - 1]["close"])
            out["since_open"] = _pct(c[-1], bars[i]["open"])
            out["open_ago"] = last_t - bars[i]["time"]
            break
    return out


def _corr(a, b, n=60):
    bt = {x["time"]: x["close"] for x in b}
    pairs = [(x["close"], bt[x["time"]]) for x in a if x["time"] in bt][-(n + 1):]
    if len(pairs) < 21:
        return None
    ra, rb = [], []
    for i in range(1, len(pairs)):
        if pairs[i - 1][0] and pairs[i][0] and pairs[i - 1][1] and pairs[i][1]:
            ra.append(math.log(pairs[i][0] / pairs[i - 1][0]))
            rb.append(math.log(pairs[i][1] / pairs[i - 1][1]))
    m = len(ra)
    if m < 20:
        return None
    ma, mb = sum(ra) / m, sum(rb) / m
    va = sum((x - ma) ** 2 for x in ra)
    vb = sum((x - mb) ** 2 for x in rb)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / math.sqrt(va * vb)


def _arrow(v):
    return "▲" if v > 0 else "▼"


def snapshot(settings=None):
    now = time.time()
    if _cache["out"] is not None and now - _cache["at"] < TTL:
        return _cache["out"]
    cfg = {**DEFAULTS, **((settings or {}).get("intermarket") or {})}
    out = {"enabled": bool(cfg["enabled"]), "rows": {}, "pairs": {}, "alerts": []}
    if not cfg["enabled"]:
        _cache.update(at=now, out=out)
        return out
    bars = {}
    for label in CANDS:
        try:
            s = _sym(label)
            b = synthdxy.get_rates(s, "M1", BARS) if s else None
            if b and len(b) > 20:
                bars[label] = b
                out["rows"][label] = {"symbol": s, **_metrics(b)}
        except Exception:
            pass
    gold = bars.get("GOLD")
    for lab in ("DXY", "OIL"):
        if gold and lab in bars:
            c = _corr(bars[lab], gold)
            out["pairs"][lab] = None if c is None else round(c, 2)

    if "NAS" in bars and "DXY" in bars:
        c = _corr(bars["NAS"], bars["DXY"])
        out["pairs"]["NAS_DXY"] = None if c is None else round(c, 2)

    alerts = []
    d, g, o = out["rows"].get("DXY"), out["rows"].get("GOLD"), out["rows"].get("OIL")
    n = out["rows"].get("NAS")
    if n and not n["stale"]:
        # Nasdaq moving hard: fast (5m) or sustained (15m) or since the open
        cand = []                     # (size relative to its own trigger, move, label)
        for val, thr, lab in ((n["chg5"], cfg["nas5_pct"], "in 5m"), (n["chg15"], cfg["nas_pct"], "in 15m"),
                              (n["since_open"] if (n["open_ago"] is not None and n["open_ago"] <= 7200) else None,
                               cfg["nas_open_pct"], "since the open")):
            if val is not None and abs(val) >= thr:
                cand.append((abs(val) / thr, val, lab))
        if cand:
            _, mv, tag = max(cand)
            down = mv < 0
            nm = "NAS100 " + ("▼" if down else "▲")
            dm, nc = (d["chg15"] if d else None), out["pairs"].get("NAS_DXY")
            together = (dm is not None and nc is not None and not d["stale"]
                        and dm * mv > 0 and abs(dm) >= 0.04 and nc >= cfg["nas_corr"])
            if together:
                alerts.append({
                    "level": "warning", "code": "im_nas_dxy_dn" if down else "im_nas_dxy_up",
                    "message": f"{nm} {mv:+.2f}% {tag} WITH the dollar (DXY {_arrow(dm)} {dm:+.2f}%, "
                               f"corr {nc:+.2f}) — move confirmed, {'sellers' if down else 'buyers'} in control.",
                    "say": "Nasdaq dumping with the dollar." if down else "Nasdaq rallying with the dollar."})
            else:
                alerts.append({
                    "level": "warning", "code": "im_nas_dn" if down else "im_nas_up",
                    "message": f"{nm} {mv:+.2f}% {tag} — fast move"
                               + (f", DXY {_arrow(dm)} {dm:+.2f}%" if dm is not None else "") + ".",
                    "say": "Nasdaq dumping." if down else "Nasdaq pumping."})
    if d and not d["stale"]:
        mv, tag = d["chg15"], "in 15m"
        so = d["since_open"]
        if so is not None and d["open_ago"] is not None and d["open_ago"] <= 7200 \
                and (mv is None or abs(so) > abs(mv)):
            mv, tag = so, "since the open"
        if mv is not None and abs(mv) >= cfg["dxy_pct"]:
            bear = mv < 0
            alerts.append({
                "level": "warning", "code": "im_dxy_bear" if bear else "im_dxy_bull",
                "message": f"DXY {'BEARISH' if bear else 'BULLISH'}: {mv:+.2f}% {tag} — "
                           f"dollar {'weak, gold supportive' if bear else 'strong, gold under pressure'}.",
                "say": "DXY bearish. Gold supportive." if bear else "DXY bullish. Gold under pressure."})
    if g and not g["stale"] and g["chg15"] is not None:
        for lab, row, key, nm in (("DXY", d, "dxy_pct", "DXY"), ("OIL", o, "oil_pct", "Oil")):
            if not row or row["stale"] or row["chg15"] is None:
                continue
            c = out["pairs"].get(lab)
            if c is None or c > cfg["corr"]:
                continue
            x, y = row["chg15"], g["chg15"]
            if x * y < 0 and abs(x) >= cfg[key] * 0.8 and abs(y) >= cfg["gold_pct"]:
                alerts.append({
                    "level": "warning", "code": f"im_{lab.lower()}_gold",
                    "message": f"{nm} {_arrow(x)} {x:+.2f}% while Gold {_arrow(y)} {y:+.2f}% (15m) — "
                               f"moving opposite, correlation {c:+.2f}.",
                    "say": f"{nm} and Gold moving opposite."})
    out["alerts"] = alerts

    codes = {a["code"] for a in alerts}
    for a in alerts:
        if a["code"] not in _active and not db.recent_event_exists("intermarket", 900, symbol=a["code"]):
            db.log_event("intermarket", a["message"], severity="warning", symbol=a["code"])
    _active.clear()
    _active.update(codes)
    _cache.update(at=now, out=out)
    return out
