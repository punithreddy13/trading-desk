"""Headline bias for an instrument (NAS100 first): is today's news flow bearish or bullish?

Reads today's Hot News headlines and scores each one against themes that move the Nasdaq:
AI / big-tech regulation (hearings, legislation, moratoriums, "rein in"), an AI or tech selloff,
"$X trillion wiped out", hawkish rates and chip tariffs on the bearish side; tech rallies, rate
cuts and blow-out earnings on the bullish side. Recent headlines count more than old ones.

Then it checks the PRICE: does NAS100's move today agree with the headlines? A bias the price
already confirms is stronger evidence than headlines alone -- but by the time the news is out,
a lot of the move may already be done. The dashboard says so; this is a bias, not a signal.
"""
import re
import time

from . import hotnews

# (theme, weight, pattern). A headline can hit several themes; each counts once.
BEAR = [
    ("AI / tech regulation", 3.0, re.compile(
        r"\b(rein in|crack(?:s|ing)? ?down|regulat\w*|moratorium|hearings?|legislation|probe\w*|antitrust|curbs?|"
        r"ban(?:s|ned)?|brief congress|investigat\w*)\b.{0,60}\b(AI|artificial intelligence|tech|data[- ]cent\w+|"
        r"chips?|semiconductor\w*|nvidia|big tech|buildout)\b|\b(AI|artificial intelligence|tech|data[- ]cent\w+|"
        r"buildout)\b.{0,60}\b(rein in|crack ?down|regulat\w*|moratorium|hearings?|legislation|curbs?)\b", re.I)),
    ("AI selloff / fears", 3.0, re.compile(
        r"\bAI\b.{0,30}\b(sell-?off|fears?|slowdown|bubble|backlash|trade (?:comes apart|collaps\w*|is getting tested|unravel\w*)|"
        r"stocks? (?:plunge|fall|drop|tumble|slide|sink|crash))|\b(collapsing|crumbling) AI trade|"
        r"data-?cent(?:re|er) backlash", re.I)),
    ("Tech / Nasdaq selloff", 2.0, re.compile(
        r"\b(tech|nasdaq|magnificent 7|mag 7|chip\w*|semiconductor\w*|nvidia|tesla|wall street)\b.{0,60}\b(plunge\w*|rout|"
        r"crash\w*|tumbl\w*|sinks?|slump\w*|sell-?off|correction|bear market|worst day|carnage|leads? .{0,20} lower|"
        r"drops? into|loses? \$?[\d.,]+ ?(?:trillion|billion))", re.I)),
    ("Trillions wiped out", 2.0, re.compile(r"\b(wipe[sd]? out|wipeout|loses?|erase[sd]?)\b.{0,40}\btrillion", re.I)),
    ("Risk-off / safe havens", 1.0, re.compile(
        r"\b(flock|flee|rush)\w* to\b.{0,30}\b(safety|treasur\w*|gold|haven)|safe-haven\b.{0,30}\b(bid|lifts?|demand)", re.I)),
    # rates only matter for the Nasdaq when they are US rates (a hawkish BoJ or a Banxico cut is not this)
    ("Hawkish Fed / yields", 1.0, re.compile(
        r"\b(fed|fomc|powell|federal reserve|treasur\w*|u\.?s\.? yields?|10-year)\b.{0,50}\b(rate hike|hikes?|hawkish|"
        r"surge|jump|spike|soar)|\b(december|fed) hike bets\b(?! fade)", re.I)),
    ("Chip tariffs / export curbs", 2.0, re.compile(
        r"\b(tariffs?|export controls?|export curbs?)\b.{0,40}\b(chips?|semiconductor\w*|tech)\b", re.I)),
]
BULL = [
    ("Tech / Nasdaq rally", 2.0, re.compile(
        r"\b(tech|nasdaq|AI stocks?|nvidia|chip\w*|semiconductor\w*|magnificent 7)\b.{0,50}\b(rall\w*|surg\w*|soar\w*|jumps?|"
        r"rebound\w*|record high|all-time high)", re.I)),
    ("Fed cuts / dovish", 1.0, re.compile(
        r"\b(fed|fomc|powell|federal reserve)\b.{0,50}\b(rate cuts?|cuts?|dovish|pivot)|\bhike bets fade\b", re.I)),
    ("Strong tech earnings", 1.5, re.compile(
        r"\b(nvidia|microsoft|apple|meta|alphabet|amazon|tech)\b.{0,50}\b(beats? (?:estimates|expectations)|record revenue)", re.I)),
    ("AI boom / deals", 1.0, re.compile(r"\bAI (boom|rally|spending surge)|\b(tariff|trade) (deal|truce|pause)\b", re.I)),
]
SKIP_SOURCES = {"Markets", "Calendar"}      # price-move and data lines: price is checked separately


def _score(title):
    bear = [(n, w) for n, w, p in BEAR if p.search(title)]
    bull = [(n, w) for n, w, p in BULL if p.search(title)]
    return bear, bull


def nas100(day_start, now=None, price=None):
    """Bias from headlines published since day_start (epoch seconds, the viewer's local midnight)."""
    now = now or time.time()
    snap = hotnews.snapshot(30)
    rows, themes, seen = [], {}, set()
    bear_pts = bull_pts = 0.0
    for it in snap["items"]:
        if it["ts"] < day_start or it.get("source") in SKIP_SOURCES:
            continue
        key = re.sub(r"[^a-z0-9]+", " ", re.sub(r"^\((urgent|lead|2nd lead|update)\)\s*", "", it["title"].lower())).strip()
        if key in seen:                    # same story from two feeds (BBC World + Business, URGENT repeats)
            continue
        seen.add(key)
        bear, bull = _score(it["title"])
        if not bear and not bull:
            continue
        age_h = (now - it["ts"]) / 3600
        rec = 1.0 if age_h <= 6 else 0.7 if age_h <= 12 else 0.5      # fresher news counts more
        b = sum(w for _, w in bear) * rec
        u = sum(w for _, w in bull) * rec
        bear_pts += b
        bull_pts += u
        for n, _ in bear:
            themes[n] = themes.get(n, 0) + 1
        for n, _ in bull:
            themes["+" + n] = themes.get("+" + n, 0) + 1
        rows.append({"ts": it["ts"], "title": it["title"], "source": it["source"], "link": it.get("link"),
                     "dir": "bear" if b > u else "bull" if u > b else "mixed",
                     "themes": [n for n, _ in bear] + [n for n, _ in bull], "pts": round(b - u, 2)})
    net = bear_pts - bull_pts
    lean = "bearish" if net > 0 else "bullish" if net < 0 else "neutral"
    mag = abs(net)
    strength = "strong" if mag >= 12 else "moderate" if mag >= 5 else "weak" if mag >= 2 else "none"
    if strength == "none":
        lean = "neutral"
    conf = None
    if price and price.get("day_pct") is not None and lean != "neutral":
        d = price["day_pct"]
        conf = (d < -0.3 and lean == "bearish") or (d > 0.3 and lean == "bullish")
        conf = "confirms" if conf else ("against" if abs(d) > 0.3 else "flat")
    rows.sort(key=lambda r: (-abs(r["pts"]), -r["ts"]))
    return {"symbol": "NAS100", "lean": lean, "strength": strength, "net": round(net, 1),
            "bear_pts": round(bear_pts, 1), "bull_pts": round(bull_pts, 1),
            "themes": sorted(themes.items(), key=lambda kv: -kv[1]), "headlines": rows[:12],
            "count": len(rows), "price": price, "price_check": conf, "day_start": day_start,
            "live": snap.get("live")}
