"""Intermarket page: Gold vs DXY vs Oil (+ US 10Y), the way a gold trader reads them together.

The idea (from the user's reference stream): find the swing TURNS on each market and check
whether they line up -- e.g. gold TOPPED at the same time the dollar and oil BOTTOMED. When the
dollar and oil turn up together while gold rolls over, the inverse relationship is in play and
gold is under pressure for as long as DXY / oil keep rising (and the reverse for a gold low).
US 10-year yields give the bigger picture: falling yields support gold, rising yields weigh on it.

Turns come from a ZigZag on each market's highs/lows with a per-market reversal size, so small
wiggles are ignored. Everything here is description, not a trade signal.
"""
import time
import urllib.request
from datetime import datetime, timezone

from . import intermarket
from . import synthdxy

# mode -> per-market (timeframe, bars, zigzag reversal %), how far back, and how close is "together"
MODES = {
    "intraday": {"GOLD": ("M15", 400, 0.35), "DXY": ("M30", 300, 0.12), "OIL": ("M15", 400, 0.7),
                 "NAS": ("M15", 400, 0.45), "lookback_h": 48, "align_min": 150},
    "daily":    {"GOLD": ("H1", 300, 0.9), "DXY": ("H1", 300, 0.3), "OIL": ("H1", 300, 1.8),
                 "NAS": ("H1", 300, 1.2), "lookback_h": 240, "align_min": 8 * 60},
    "weekly":   {"GOLD": ("H4", 400, 2.0), "DXY": ("H4", 400, 0.7), "OIL": ("H4", 400, 4.0),
                 "NAS": ("H4", 400, 2.5), "lookback_h": 24 * 60, "align_min": 48 * 60},
}
SPEC = MODES["intraday"]

_t10 = {"at": 0.0, "rows": []}
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
            "{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")


def bars(label, tf=None, count=None, mode="intraday"):
    tf0, n0, _ = MODES.get(mode, SPEC).get(label, ("M15", 400, 0.5))
    sym = intermarket._sym(label)
    if not sym:
        return None, None
    return sym, synthdxy.get_rates(sym, tf or tf0, int(count or n0))


def zigzag(bs, pct):
    """Swing pivots [(time, price, 'H'|'L')] from highs/lows; a pivot is confirmed once price
    reverses pct% from it. The last, still-forming extreme is returned as unconfirmed."""
    if not bs:
        return [], None
    piv = []
    trend = 0
    hi_i = lo_i = 0
    for i, b in enumerate(bs):
        if b["high"] >= bs[hi_i]["high"]:
            hi_i = i
        if b["low"] <= bs[lo_i]["low"]:
            lo_i = i
        if trend >= 0 and b["low"] <= bs[hi_i]["high"] * (1 - pct / 100) and hi_i < i:
            piv.append((bs[hi_i]["time"], bs[hi_i]["high"], "H"))
            trend, lo_i = -1, i
        elif trend <= 0 and b["high"] >= bs[lo_i]["low"] * (1 + pct / 100) and lo_i < i:
            piv.append((bs[lo_i]["time"], bs[lo_i]["low"], "L"))
            trend, hi_i = 1, i
    forming = (bs[hi_i]["time"], bs[hi_i]["high"], "H") if trend > 0 else \
        (bs[lo_i]["time"], bs[lo_i]["low"], "L") if trend < 0 else None
    return piv, forming


def _ten_year():
    """US 10-year daily yields (this year + last year) from the Treasury's own CSV, cached 30 min."""
    if time.time() - _t10["at"] < 1800 and _t10["rows"]:
        return _t10["rows"]
    rows = {}
    y = datetime.now(timezone.utc).year
    for yr in (y - 1, y):
        try:
            raw = urllib.request.urlopen(urllib.request.Request(TREASURY.format(y=yr),
                                         headers={"User-Agent": "Mozilla/5.0"}), timeout=20).read().decode()
        except Exception:  # noqa: BLE001
            continue
        lines = [l for l in raw.splitlines() if l.strip()]
        head = [h.strip().strip('"') for h in lines[0].split(",")]
        if "10 Yr" not in head:
            continue
        k = head.index("10 Yr")
        for l in lines[1:]:
            c = [x.strip().strip('"') for x in l.split(",")]
            try:
                d = datetime.strptime(c[0], "%m/%d/%Y").strftime("%Y-%m-%d")
                rows[d] = float(c[k])
            except (ValueError, IndexError):
                continue
    if rows:
        _t10.update(at=time.time(), rows=[{"time": d, "value": v} for d, v in sorted(rows.items())])
    return _t10["rows"]


def _pct(a, b):
    return (b - a) / a * 100 if a else None


def analysis(mode="intraday"):
    spec = MODES.get(mode, SPEC)
    out = {"mode": mode if mode in MODES else "intraday", "markets": {}, "aligned": None, "ten_year": None,
           "read": [], "lookback_h": spec["lookback_h"], "tf": {k: spec[k][0] for k in ("GOLD", "DXY", "OIL", "NAS")}}
    data = {}
    for label in ("GOLD", "DXY", "OIL", "NAS"):
        sym, bs = bars(label, mode=mode)
        if not bs:
            continue
        piv, forming = zigzag(bs, spec[label][2])
        cut = bs[-1]["time"] - spec["lookback_h"] * 3600
        recent = [p for p in piv if p[0] >= cut]
        data[label] = {"sym": sym, "bars": bs, "piv": recent, "last": bs[-1]["close"]}
        out["markets"][label] = {"symbol": sym, "last": bs[-1]["close"], "tf": spec[label][0],
                                 "pivots": [{"time": t, "price": p, "type": k} for t, p, k in recent],
                                 "forming": {"time": forming[0], "price": forming[1], "type": forming[2]} if forming else None}
    g, d, o = data.get("GOLD"), data.get("DXY"), data.get("OIL")

    # most recent gold turn that the dollar and/or oil turned against at the same time
    if g:
        for t, p, k in reversed(g["piv"]):
            want = "L" if k == "H" else "H"
            match = {}
            for lab, m in (("DXY", d), ("OIL", o)):
                if not m:
                    continue
                c = [q for q in m["piv"] if q[2] == want and abs(q[0] - t) <= spec["align_min"] * 60]
                if c:
                    match[lab] = min(c, key=lambda q: abs(q[0] - t))
            if match:
                moves = {"GOLD": _pct(p, g["last"])}
                for lab, q in match.items():
                    moves[lab] = _pct(q[1], data[lab]["last"])
                out["aligned"] = {"gold": {"time": t, "price": p, "type": k},
                                  "with": {lab: {"time": q[0], "price": q[1], "type": q[2]} for lab, q in match.items()},
                                  "moves": {k2: (round(v, 2) if v is not None else None) for k2, v in moves.items()},
                                  "strength": "strong" if len(match) == 2 else "partial"}
                break

    ty = _ten_year()
    if ty:
        last = ty[-1]
        hi = max(ty[-90:], key=lambda r: r["value"])
        prev = ty[-2]["value"] if len(ty) > 1 else None
        wk = ty[-6]["value"] if len(ty) > 5 else None
        out["ten_year"] = {"series": ty[-260:], "last": last, "chg_1d_bp": round((last["value"] - prev) * 100) if prev else None,
                           "chg_1w_bp": round((last["value"] - wk) * 100) if wk else None,
                           "high_90d": hi, "off_high_bp": round((last["value"] - hi["value"]) * 100)}

    # ---- the written read ----
    a = out["aligned"]
    if a:
        gk = a["gold"]["type"]
        names = " and ".join("the dollar" if l == "DXY" else "oil" for l in a["with"])
        mv = a["moves"]
        f = lambda v: "—" if v is None else f"{v:+.2f}%"
        if gk == "H":
            out["read"].append({"tone": "bear", "text":
                f"Gold TOPPED as {names} BOTTOMED — they turned together. Since that turn: "
                + ", ".join(f"{'DXY' if l == 'DXY' else 'Oil'} {f(mv.get(l))}" for l in a["with"])
                + f", Gold {f(mv.get('GOLD'))}. While {names} {'keep' if len(a['with']) > 1 else 'keeps'} rising, gold stays under pressure."})
        else:
            out["read"].append({"tone": "bull", "text":
                f"Gold BOTTOMED as {names} TOPPED — they turned together. Since that turn: "
                + ", ".join(f"{'DXY' if l == 'DXY' else 'Oil'} {f(mv.get(l))}" for l in a["with"])
                + f", Gold {f(mv.get('GOLD'))}. While {names} {'keep' if len(a['with']) > 1 else 'keeps'} falling, gold has the tailwind."})
    elif g and d:
        out["read"].append({"tone": "neutral", "text":
            f"No clean turn lined up between gold, the dollar and oil on the {out['mode']} view — the markets are "
            "moving on their own, so the dollar/oil read is weak right now."})
    pairs = (intermarket.snapshot() or {}).get("pairs", {})
    cdg = pairs.get("DXY")
    if cdg is not None:
        out["read"].append({"tone": "bear" if cdg <= -0.3 else "neutral", "text":
            f"Gold vs DXY correlation (last hour, 1-min returns): {cdg:+.2f} — "
            + ("strongly opposite: dollar moves are driving gold right now." if cdg <= -0.3
               else "only loosely linked right now." if cdg < 0.1 else "moving together — the usual inverse link is off.")})
    t = out["ten_year"]
    if t:
        falling = t["off_high_bp"] <= -15
        out["read"].append({"tone": "bull" if falling else ("bear" if (t["chg_1w_bp"] or 0) >= 10 else "neutral"), "text":
            f"US 10-year yield {t['last']['value']:.2f}% ({t['chg_1d_bp']:+d} bp today, {t['chg_1w_bp']:+d} bp this week), "
            f"{abs(t['off_high_bp'])} bp {'below' if t['off_high_bp'] < 0 else 'from'} its 90-day high on {t['high_90d']['time']}. "
            + ("Falling yields are the bigger-picture tailwind for gold." if falling
               else "Rising yields are a headwind for gold." if (t["chg_1w_bp"] or 0) >= 10 else "Yields are flat-ish: no strong push either way.")})
    out["offset_h"] = intermarket.offset_fn() if intermarket.offset_fn else None
    return out
