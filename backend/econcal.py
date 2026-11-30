"""Economic calendar (all countries) from TradingView's free calendar endpoint.

Same source bonds.py uses for auctions. Each event carries actual / forecast / previous,
unit and scale (K, M, B, T), importance (-1 low, 0 medium, 1 high -> 1..3 here), the
period it covers, the publishing agency and a description.

Ranges are cached briefly: today's window refreshes every 60 s so actuals appear
soon after they print; ranges entirely in the past or far future are kept longer.
"""
import concurrent.futures as cf
import json
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

TV_URL = "https://economic-calendar.tradingview.com/events"
HEADERS = {"Origin": "https://www.tradingview.com", "User-Agent": "Mozilla/5.0"}

_cache = {}          # (from_iso, to_iso) -> (fetched_at, events)
_lock = threading.Lock()

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _period_short(period, ref_date):
    """'Sep. 2026' -> 'Sep', 'Q3 2026' -> 'Q3', week-ending dates -> 'Nov/04'."""
    if ref_date and period and re.match(r"^\s*(\d|w/o)", period, re.I):   # weekly: show the week's date
        try:
            return datetime.fromisoformat(ref_date.replace("Z", "+00:00")).strftime("%b/%d")
        except ValueError:
            pass
    if not period:
        return ""
    m = re.match(r"^\s*(Q[1-4])", period)
    if m:
        return m.group(1)
    m = re.match(r"^\s*([A-Za-z]{3})", period)
    if m and m.group(1).lower() in _MONTHS:
        return m.group(1).title()
    return period.strip()[:12]


def _norm(e):
    try:
        ts = datetime.fromisoformat(e["date"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError):
        return None
    imp = e.get("importance")
    imp = 3 if imp == 1 else 2 if imp == 0 else 1
    return {
        "id": e.get("id"), "ts": ts, "country": e.get("country"), "currency": e.get("currency"),
        "title": e.get("title") or e.get("indicator") or "", "importance": imp,
        "actual": e.get("actual"), "forecast": e.get("forecast"), "previous": e.get("previous"),
        "unit": e.get("unit"), "scale": e.get("scale"), "period": e.get("period"),
        "period_short": _period_short(e.get("period"), e.get("referenceDate")),
        "source": e.get("source"), "source_url": e.get("source_url"), "comment": e.get("comment"),
        "category": e.get("category"), "indicator": e.get("indicator"),
    }


# ---- ForexFactory merge ---------------------------------------------------------
# TradingView's free calendar has the widest coverage but often no consensus forecast
# and no speeches. ForexFactory's calendar PAGE has both, plus a better/worse verdict that
# knows "lower jobless claims = good". So: TV is the base, FF fills forecasts/previous,
# colours the actual, and adds what TV lacks (speeches, budgets, auctions, holidays).
FF_PAGE = "https://www.forexfactory.com/calendar?week={}"
_ff_cache = {}            # week key -> (fetched_at, events)
CUR_COUNTRY = {"USD": "US", "EUR": "EU", "GBP": "GB", "JPY": "JP", "CHF": "CH", "CAD": "CA", "AUD": "AU",
               "NZD": "NZ", "CNY": "CN"}
FF_IMP = {"high": 3, "medium": 2, "low": 1, "holiday": 1}
SYN = [(r"\bunemployment claims\b", "initial jobless claims"), (r"\bnatural gas storage\b", "natural gas stocks"),
       (r"\bofficial bank rate\b", "interest rate"), (r"\bcash rate\b", "interest rate"),
       (r"\bfederal funds rate\b", "interest rate"), (r"\bmain refinancing rate\b", "interest rate"),
       (r"\bovernight rate\b", "interest rate"), (r"\bm/m\b", "mom"), (r"\by/y\b", "yoy"), (r"\bq/q\b", "qoq"),
       (r"\bprelim\b", ""), (r"\bflash\b", ""), (r"\bfinal\b", ""), (r"\bgerman\b", ""), (r"\bfrench\b", ""),
       (r"\bitalian\b", ""), (r"\bspanish\b", ""), (r"\bnonfarm\b", "non farm")]
STOP = {"the", "of", "and", "for", "a", "s", "sa", "nsa", "change", "rate", "index", "us"}
FF_ONLY = re.compile(r"speaks|speech|testifies|press conference|budget|auction|minutes|holiday|summit|"
                     r"monetary policy (?:report|summary|statement)|meetings?|election", re.I)


def _tokens(t):
    t = (t or "").lower()
    for pat, rep in SYN:
        t = re.sub(pat, rep, t)
    return {w for w in re.findall(r"[a-z0-9]+", t) if w not in STOP}


_ff_locks = {}            # week key -> lock: pieces fetched in parallel share edge weeks; scrape each once


def _ff_week(sunday):
    key = sunday.strftime("%b").lower() + f"{sunday.day}.{sunday.year}"
    with _lock:
        wl = _ff_locks.setdefault(key, threading.Lock())
    with wl:
        return _ff_week_get(sunday, key)


def _ff_week_get(sunday, key):
    now = time.time()
    this_week = sunday.timestamp() <= now < sunday.timestamp() + 7 * 86400 + 86400
    with _lock:
        hit = _ff_cache.get(key)
        if hit and now - hit[0] < (240 if this_week else 3600):
            return hit[1]
    from .ffnews import _ff_days, HEADERS_FF_PAGE
    raw = urllib.request.urlopen(urllib.request.Request(FF_PAGE.format(key), headers=HEADERS_FF_PAGE),
                                 timeout=20).read().decode("utf-8", "ignore")
    out = []
    for d in _ff_days(raw):
        for e in d.get("events", []):
            if not e.get("dateline"):
                continue
            out.append({"ts": int(e["dateline"]), "currency": e.get("currency") or "", "name": e.get("name") or "",
                        "imp": FF_IMP.get((e.get("impactName") or "").lower(), 1),
                        "holiday": (e.get("impactName") or "").lower() == "holiday",
                        "actual": (e.get("actual") or "").strip() or None,
                        "forecast": (e.get("forecast") or "").strip() or None,
                        "previous": (e.get("previous") or "").strip() or None,
                        "revision": (e.get("revision") or "").strip() or None,
                        "bw": e.get("actualBetterWorse") or 0, "id": e.get("id")})
    with _lock:
        _ff_cache[key] = (now, out)
    return out


def _ff_range(start, end):
    d = start.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    d -= timedelta(days=(d.weekday() + 1) % 7)                 # back to Sunday
    out = []
    for _ in range(8):
        if d > end:
            break
        try:
            out += _ff_week(d)
        except Exception:  # noqa: BLE001 -- FF down: TV alone still works
            pass
        d += timedelta(days=7)
    lo, hi = start.timestamp() - 600, end.timestamp() + 600
    return [e for e in out if lo <= e["ts"] < hi]


def _merge(tv, ff):
    by_cur = {}
    for e in tv:
        by_cur.setdefault(e["currency"], []).append(e)
    added = []
    for f in ff:
        cands = [e for e in by_cur.get(f["currency"], []) if abs(e["ts"] - f["ts"]) <= 300 and not e.get("_ff")]
        ft = _tokens(f["name"])
        best, score = None, 0.0
        for e in cands:
            et = _tokens(e["title"])
            j = len(ft & et) / max(1, len(ft | et))
            if j > score:
                best, score = e, j
        if best is not None and score >= 0.34:
            best["_ff"] = True
            if f["forecast"]:
                best["forecast_txt"] = f["forecast"]
            if f["previous"]:
                best["previous_txt"] = f["previous"] + (f" (rev {f['revision']})" if f["revision"] else "")
            if best.get("actual") is None and f["actual"]:
                best["actual_txt"] = f["actual"]
            if f["bw"] in (1, 2):
                best["bw"] = f["bw"]
            best["importance"] = max(best["importance"], f["imp"])
            continue
        if cands and not FF_ONLY.search(f["name"]):
            continue                     # probably the same release under another name: don't duplicate
        added.append({"id": f"ff{f['id']}", "ts": f["ts"], "country": CUR_COUNTRY.get(f["currency"], ""),
                      "currency": f["currency"], "title": f["name"], "importance": f["imp"],
                      "actual": None, "forecast": None, "previous": None, "unit": None, "scale": None,
                      "actual_txt": f["actual"], "forecast_txt": f["forecast"],
                      "previous_txt": (f["previous"] + (f" (rev {f['revision']})" if f["revision"] else ""))
                      if f["previous"] else None,
                      "bw": f["bw"] if f["bw"] in (1, 2) else None, "period": None, "period_short": "",
                      "source": "ForexFactory", "source_url": None, "comment": None,
                      "category": ("speech" if re.search(r"speaks|speech|testif|press conference", f["name"], re.I)
                                   else "bnd" if re.search(r"auction", f["name"], re.I)
                                   else "gov" if re.search(r"budget|election", f["name"], re.I)
                                   else "mny" if re.search(r"minutes|monetary policy", f["name"], re.I) else None),
                      "indicator": None,
                      "holiday": f["holiday"]})
    for e in tv:
        e.pop("_ff", None)
    return sorted(tv + added, key=lambda x: (x["ts"], -x["importance"]))


def fetch(start, end):
    """Events with start <= time < end (aware datetimes), oldest first."""
    f = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:00.000Z")
    t = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:00.000Z")
    key = (f, t)
    now = time.time()
    ttl = (60 if start.timestamp() - 86400 < now < end.timestamp() + 86400
           else 3 * 3600 if end.timestamp() < now - 86400 else 900)   # long past: the numbers are final
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    for attempt in range(3):              # a long pick is many calls: one network blip shouldn't fail them all
        try:
            raw = urllib.request.urlopen(urllib.request.Request(f"{TV_URL}?from={f}&to={t}", headers=HEADERS),
                                         timeout=20).read()
            break
        except Exception:  # noqa: BLE001
            if attempt == 2:
                raise
            time.sleep(1.5 * (attempt + 1))
    res = json.loads(raw).get("result", []) or []
    evs = sorted((x for x in (_norm(e) for e in res) if x), key=lambda x: (x["ts"], -x["importance"]))
    try:
        evs = _merge(evs, _ff_range(start, end))
    except Exception:  # noqa: BLE001 -- never lose the TV calendar over the FF extras
        pass
    evs = [e for e in evs if start.timestamp() <= e["ts"] < end.timestamp()]
    # lower-is-better releases (jobless claims, unemployment): the table colours them the other way round
    from .econdetail import EXPLAIN          # lazy: econdetail imports this module
    for e in evs:
        e["inv"] = next((inv for pat, *_x, inv in EXPLAIN if re.search(pat, e["title"] or "", re.I)), False)
    with _lock:
        _cache[key] = (now, evs)
        if len(_cache) > 80:                     # keep the cache small (a 6-month pick is 14 pieces)
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:20]:
                _cache.pop(k, None)
    return evs


# TradingView returns at most 2,000 events per call and all countries run ~80 a day, so anything past
# ~3 weeks came back silently cut short. Ranges are fetched in 2-week pieces (each cached on its own)
# and joined; the cap keeps a custom pick to about 6 months.
PIECE = timedelta(days=14)
MAX_SPAN = timedelta(days=190)


def range_events(from_ts, to_ts):
    start = datetime.fromtimestamp(from_ts, timezone.utc)
    end = datetime.fromtimestamp(to_ts, timezone.utc)
    if end <= start:
        raise ValueError("the end date is before the start date")
    if end - start > MAX_SPAN:
        raise ValueError("pick at most about 6 months (190 days)")
    # round to the minute so the cache key repeats between polls
    start = start.replace(second=0, microsecond=0)
    end = end.replace(second=0, microsecond=0)
    pieces, a = [], start
    while a < end:
        pieces.append((a, min(a + PIECE, end)))
        a += PIECE
    if len(pieces) == 1:
        return fetch(start, end)
    with cf.ThreadPoolExecutor(4) as ex:
        parts = list(ex.map(lambda p: fetch(*p), pieces))
    seen, out = set(), []
    for evs in parts:
        for e in evs:
            if e["id"] not in seen:
                seen.add(e["id"])
                out.append(e)
    return out
