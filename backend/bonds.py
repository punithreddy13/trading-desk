"""US Treasury / bond news: the daily yield curve plus the auction calendar.

Two sources, both free and key-less:

  * **US Treasury** publishes the official daily yield curve as CSV. This is the
    primary source — it is the actual government print, not a broker's quote.
  * **TradingView's economic calendar** carries every Treasury auction
    (3-Month Bill through 30-Year Bond and TIPS), Refunding announcements and
    the Monthly Budget Statement. ForexFactory's free weekly feed does NOT
    list auctions at all, which is why `ffnews.py` never shows them.

Why a gold/DXY trader cares: real yields are the single biggest driver of gold.
A hot 10-year auction that pushes yields up is usually gold-negative and
dollar-positive, and a weak one the reverse. The 2s10s spread is the standard
recession tell — negative means the curve is inverted.

Everything is cached to disk. The curve only changes once per business day, so
a dead network should show yesterday's print rather than an empty panel.
"""
import json
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE = Path(__file__).resolve().parent.parent / "data" / "bonds_cache.json"

TREASURY_CSV = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
    "&field_tdr_date_value={year}&page&_format=csv")
TV_URL = "https://economic-calendar.tradingview.com/events"

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
HEADERS_TV = {"Origin": "https://www.tradingview.com", "User-Agent": "Mozilla/5.0"}

# what counts as bond news on the TV calendar
BOND_EVENT = re.compile(
    r"(bill auction|note auction|bond auction|tips auction|treasury refunding"
    r"|monthly budget statement|foreign bond investment|treasury currency)", re.I)

# tenors we surface, in curve order
TENORS = ["1 Mo", "3 Mo", "6 Mo", "1 Yr", "2 Yr", "5 Yr", "7 Yr", "10 Yr",
          "20 Yr", "30 Yr"]

CURVE_TTL = 1800      # 30 min — the print only lands once a business day
AUCTION_TTL = 900


def _load():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(cache):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(cache), encoding="utf-8")
    except OSError:
        pass


def _get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _split_csv(line):
    """CSV split that respects quoted headers like \"1.5 Month\"."""
    out, cur, q = [], "", False
    for ch in line:
        if ch == '"':
            q = not q
        elif ch == "," and not q:
            out.append(cur); cur = ""
        else:
            cur += ch
    out.append(cur)
    return [c.strip() for c in out]


def fetch_curve():
    """Latest two business days of the Treasury yield curve."""
    year = datetime.now(timezone.utc).year
    txt = _get(TREASURY_CSV.format(year=year), HEADERS)
    lines = [l for l in txt.strip().split("\n") if l.strip()]
    if len(lines) < 2:
        raise ValueError("empty Treasury response")
    head = _split_csv(lines[0])
    rows = [_split_csv(l) for l in lines[1:3]]     # newest first

    def as_map(row):
        m = {}
        for k, v in zip(head, row):
            try:
                m[k] = float(v)
            except (TypeError, ValueError):
                m[k] = None
        return m

    latest = as_map(rows[0])
    prev = as_map(rows[1]) if len(rows) > 1 else {}

    tenors = []
    for t in TENORS:
        y, p = latest.get(t), prev.get(t)
        if y is None:
            continue
        tenors.append({
            "tenor": t, "yield": y,
            "prev": p,
            "change_bp": round((y - p) * 100, 1) if p is not None else None,
        })

    def spread(a, b):
        x, y = latest.get(a), latest.get(b)
        return round((x - y) * 100, 1) if (x is not None and y is not None) else None

    s_2s10s = spread("10 Yr", "2 Yr")
    return {
        "date": latest.get("Date") or rows[0][0],
        "prev_date": (prev.get("Date") or (rows[1][0] if len(rows) > 1 else None)),
        "tenors": tenors,
        "spreads": {
            "2s10s": s_2s10s,
            "3m10y": spread("10 Yr", "3 Mo"),
            "5s30s": spread("30 Yr", "5 Yr"),
        },
        "inverted": bool(s_2s10s is not None and s_2s10s < 0),
        "fetched_at": time.time(),
        "source": "US Treasury daily yield curve",
    }


def fetch_auctions(days_back=10, days_ahead=21):
    """Treasury auctions and funding events from the TV calendar."""
    now = datetime.now(timezone.utc)
    params = (f"?from={(now - timedelta(days=days_back)).strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
              f"&to={(now + timedelta(days=days_ahead)).strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
              "&countries=US")
    res = json.loads(_get(TV_URL + params, HEADERS_TV)).get("result", [])
    out = []
    for e in res:
        title = e.get("title") or ""
        if not BOND_EVENT.search(title):
            continue
        try:
            ts = datetime.fromisoformat(
                e["date"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, TypeError):
            continue
        out.append({
            "ts": ts, "title": title,
            "actual": e.get("actual"), "forecast": e.get("forecast"),
            "previous": e.get("previous"),
            "importance": e.get("importance"),
        })
    out.sort(key=lambda x: x["ts"])
    return {"events": out, "fetched_at": time.time(),
            "source": "TradingView economic calendar"}


def _by_day(events, now=None):
    """Group into named days — 'what's on Tuesday' is how people read this."""
    now = now or time.time()
    today = datetime.fromtimestamp(now, timezone.utc).date()
    days = {}
    for e in events:
        dt = datetime.fromtimestamp(e["ts"], timezone.utc)
        key = dt.date().isoformat()
        d = days.setdefault(key, {
            "date": key,
            "weekday": dt.strftime("%A"),
            "label": dt.strftime("%A, %b %d"),
            "delta_days": (dt.date() - today).days,
            "events": [],
        })
        d["events"].append({**e, "time": dt.strftime("%H:%M"),
                            "released": e["ts"] <= now,
                            "in_sec": int(e["ts"] - now)})
    for d in days.values():
        if d["delta_days"] == 0:
            d["label"] = "Today · " + d["label"]
        elif d["delta_days"] == 1:
            d["label"] = "Tomorrow · " + d["label"]
    return [days[k] for k in sorted(days)]


def snapshot(force=False):
    cache = _load()
    now = time.time()
    err = []

    curve = cache.get("curve")
    if force or not curve or now - curve.get("fetched_at", 0) > CURVE_TTL:
        try:
            curve = fetch_curve()
            cache["curve"] = curve
        except Exception as e:
            err.append(f"yield curve: {e}")

    auc = cache.get("auctions")
    if force or not auc or now - auc.get("fetched_at", 0) > AUCTION_TTL:
        try:
            auc = fetch_auctions()
            cache["auctions"] = auc
        except Exception as e:
            err.append(f"auctions: {e}")

    if cache:
        _save(cache)

    events = (auc or {}).get("events", [])
    upcoming = [e for e in events if e["ts"] > now]
    return {
        "curve": curve,
        "days": _by_day(events, now),
        "next": (dict(upcoming[0], in_sec=int(upcoming[0]["ts"] - now))
                 if upcoming else None),
        "recent": [e for e in events if e["ts"] <= now][-6:][::-1],
        "upcoming_count": len(upcoming),
        "curve_stale": bool(curve and now - curve.get("fetched_at", 0) > 6 * 3600),
        "errors": err,
    }
