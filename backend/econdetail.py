"""Economic-calendar event detail: recent releases + a plain-English explainer.

Used by the drop-down panel that opens when you click an event (like tradefuse):
WHAT IT IS / WHY IT MATTERS / HOW TO READ IT, the source, how often it is released,
the next release, and a chart + table of the last ~12 releases.

History comes from the same TradingView calendar, fetched per COUNTRY in 60-day chunks
(the endpoint returns at most 2,000 events per request, and the US alone fills that in
about four months) and matched by TradingView's stable `indicator` code -- titles vary.
"""
import concurrent.futures as cf
import json
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from .econcal import HEADERS, TV_URL, _lock, _norm

CHUNK_DAYS = 60
_hist_cache = {}          # (country, chunk_start) -> (fetched_at, raw events)


def _chunk(country, start):
    key = (country, start.strftime("%Y-%m-%d"))
    end = start + timedelta(days=CHUNK_DAYS)
    now = time.time()
    ttl = 6 * 3600 if end.timestamp() > now - 86400 else 7 * 86400
    with _lock:
        hit = _hist_cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    url = (f"{TV_URL}?from={start:%Y-%m-%dT00:00:00.000Z}&to={end:%Y-%m-%dT00:00:00.000Z}"
           f"&countries={country}")
    res = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS),
                                            timeout=25).read()).get("result", []) or []
    with _lock:
        _hist_cache[key] = (now, res)
        if len(_hist_cache) > 200:
            for k in sorted(_hist_cache, key=lambda k: _hist_cache[k][0])[:50]:
                _hist_cache.pop(k, None)
    return res


def _cadence(ts_list, title):
    if re.search(r"rate decision|interest rate\b|bank rate|cash rate", title, re.I):
        return "Scheduled meetings"
    if len(ts_list) < 3:
        return "Irregular"
    gaps = sorted((b - a) / 86400 for a, b in zip(ts_list, ts_list[1:]))
    g = gaps[len(gaps) // 2]
    return ("Weekly" if g < 10 else "Monthly" if g < 45 else "Quarterly" if g < 120
            else "Twice a year" if g < 250 else "Yearly")


# (pattern, what it is, why it matters, how to read it, inverted?)  {cur} = the currency
EXPLAIN = [
    (r"rate decision|interest rate\b|bank rate|cash rate|refinancing rate|policy rate",
     "The central bank's decision on its main policy interest rate, the rate that anchors borrowing costs "
     "across the economy. It comes with a statement explaining the vote and, at most banks, guidance on what comes next.",
     "The single most important scheduled event for a currency. The decision itself is usually priced in by the "
     "time it lands; the surprise comes from the statement, the vote split, new forecasts and the guidance on future "
     "moves. Compare the outcome with what markets had priced, not just with the forecast.",
     "A higher rate than expected, or a more hawkish message, usually lifts the {cur}; a cut or a dovish tone weighs "
     "on it. Gold tends to fall on a hawkish surprise. The press conference that follows can reverse the first reaction.",
     False),
    (r"jobless claims|unemployment claims|claimant count|unemployment rate|unemployment change",
     "A measure of labour-market slack: how many people are out of work or newly claiming benefits.",
     "Labour markets drive wages and spending, and central banks watch them closely when setting rates. "
     "A turn in this series is often the first sign the economy is cooling or overheating.",
     "This one reads INVERTED: a LOWER number than expected is good for the economy and usually lifts the {cur}; "
     "a higher number is dovish, weighs on the {cur} and tends to support gold.",
     True),
    (r"payrolls|employment change|jolts|job openings|\badp\b|employment\b",
     "A count of jobs added (or open) in the economy over the period.",
     "Employment is half of most central banks' mandate. Strong hiring keeps wage pressure and rate-hike odds up; "
     "weak hiring brings cuts closer.",
     "A higher number than expected is usually positive for the {cur} and negative for gold; a miss does the reverse. "
     "Revisions to the previous release can matter as much as the headline.",
     False),
    (r"\bcpi\b|inflation|\bpce\b|\bppi\b|price index|prices\b|hicp|earnings|wage",
     "A measure of how fast prices (or wages) are rising.",
     "Inflation is what central banks are trying to control, so a surprise here moves rate expectations directly. "
     "Core measures (ex food and energy) and wage growth are watched most closely.",
     "Hotter than expected is hawkish: the {cur} usually rises and gold often falls. Cooler than expected is dovish "
     "and does the reverse.",
     False),
    (r"\bgdp\b|growth rate",
     "The broadest measure of economic output over the period.",
     "Shows whether the economy is expanding or contracting. Markets react most to the first (advance or flash) "
     "reading; later revisions usually matter less.",
     "Stronger growth than expected usually supports the {cur}; a contraction or a big miss weighs on it.",
     False),
    (r"\bpmi\b|\bism\b|business confidence|sentiment|confidence|optimism|\bifo\b|\bzew\b",
     "A survey of businesses or consumers about current conditions and expectations. On a PMI, above 50 means expansion.",
     "Surveys land early in the month, before the hard data, so they are an early read on where the economy is heading.",
     "A higher reading than expected is usually positive for the {cur}; a drop below 50 or a big miss weighs on it.",
     False),
    (r"retail sales|spending|consumption",
     "A measure of what households are spending.",
     "Consumer spending is the largest part of most economies, so this is a direct read on demand.",
     "Stronger spending than expected usually lifts the {cur}; a miss weighs on it.",
     False),
    (r"trade balance|current account|exports|imports|investment",
     "Flows of goods, services or capital between the country and the rest of the world.",
     "Feeds into GDP and into demand for the currency itself.",
     "A bigger surplus (or inflow) than expected is usually mildly positive for the {cur}.",
     False),
    (r"speaks|speech|testif|press conference",
     "A scheduled public appearance by a central-bank or government official.",
     "Officials use speeches to steer expectations between policy meetings. A change of tone can move the market "
     "more than a data release.",
     "Hawkish remarks (worried about inflation, open to hikes) usually lift the {cur}; dovish remarks weigh on it. "
     "Listen for anything about the next meeting.",
     False),
    (r"auction",
     "A government debt auction: the yield the Treasury had to pay and how much demand there was.",
     "Weak demand (low bid-to-cover, a high yield) pushes yields up across the curve, which matters for the "
     "{cur} and for gold.",
     "A higher yield than the previous auction usually supports the {cur} and weighs on gold.",
     False),
    (r"inventor|stocks change|storage",
     "A weekly change in commodity inventories (crude oil, gasoline, natural gas).",
     "Moves the price of the commodity itself far more than the currency.",
     "A smaller build (or a bigger draw) than expected is bullish for the commodity price.",
     False),
    (r"mortgage|housing|home sales|building|construction",
     "A read on the housing market: borrowing costs, approvals, starts or sales.",
     "Housing is very sensitive to interest rates, so it shows how hard policy is biting.",
     "Stronger housing data than expected is mildly positive for the {cur}.",
     False),
]


def explain(title, currency, comment=None):
    cur = currency or "currency"
    for pat, what, why, how, inv in EXPLAIN:
        if re.search(pat, title or "", re.I):
            return {"what": comment or what, "why": why, "how": how.format(cur=cur), "inverted": inv}
    return {"what": comment or "A scheduled economic release.",
            "why": "Market impact depends on how far the actual lands from the forecast, and on how much "
                   "attention the market is paying to this part of the economy right now.",
            "how": f"Better than expected usually supports the {cur}; worse weighs on it.", "inverted": False}


def detail(country, title, indicator=None, around=None, currency=None, comment=None):
    """Recent releases of one event (same indicator, else same title) + explainer."""
    if not country or not re.match(r"^[A-Z]{2}$", country):
        return {"releases": [], "cadence": None, "next_ts": None, **explain(title, currency, comment)}
    now = datetime.now(timezone.utc)
    d = (now - timedelta(days=400)).replace(hour=0, minute=0, second=0, microsecond=0)
    starts = []
    while d < now + timedelta(days=90):
        starts.append(d)
        d += timedelta(days=CHUNK_DAYS)
    raw = []
    with cf.ThreadPoolExecutor(4) as ex:
        for res in ex.map(lambda s: _chunk(country, s), starts):
            raw += res

    def same(e):
        if indicator and e.get("indicator"):
            return e["indicator"] == indicator
        return (e.get("title") or "") == title

    rows, seen = [], set()
    for e in raw:
        if not same(e):
            continue
        n = _norm(e)
        if not n or n["id"] in seen:
            continue
        seen.add(n["id"])
        rows.append(n)
    rows.sort(key=lambda x: x["ts"])
    nowts = now.timestamp()
    past = [r for r in rows if r["ts"] <= nowts + 60]
    upcoming = [r for r in rows if r["ts"] > nowts + 60]
    keep = past[-12:] + upcoming[:1]
    if around and not any(abs(r["ts"] - around) < 3600 for r in keep):
        keep += [r for r in rows if abs(r["ts"] - around) < 3600][:1]
        keep.sort(key=lambda x: x["ts"])
    nxt = next((r for r in upcoming if not around or r["ts"] > around + 3600), None)
    return {"releases": [{k: r[k] for k in ("id", "ts", "period", "period_short", "actual", "forecast",
                                            "previous", "unit", "scale")} for r in keep],
            "cadence": _cadence([r["ts"] for r in rows], title or ""),
            "next_ts": nxt["ts"] if nxt else None, **explain(title, currency, comment)}
