"""High-impact USD news for the prop desk. ForexFactory end to end.

  - SCHEDULE: FF's official weekly JSON feed (ff_calendar_thisweek.json) --
    title, time, impact folder colour, forecast, previous. It has no `actual`
    key at all; that is a property of the feed, not a gap in today's data.
  - ACTUALS: FF's own calendar PAGE, which embeds the same week in a
    `calendarComponentStates` blob that DOES carry `actual`, plus FF's
    better/worse flag and any revision. Same publisher as the schedule, so the
    titles are byte-identical and matching is exact.

TradingView remains wired in as a fallback only, writing with `setdefault` so
an FF value always wins. It used to be the primary actuals source, which
required matching FF titles against TV titles -- and that silently failed on
every revised release, because FF says "Prelim GDP q/q" where TV says "GDP
Growth Rate QoQ 2nd Est". The dashboard showed those as released with a blank
actual, which is indistinguishable from a release that has not printed.

Both are cached to disk: a dead network gives you a stale calendar, not a blank
one, and a blank news panel on NFP morning is exactly when you'd trade blind.
"""
import json
import re
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import playbook

STATE = Path(__file__).resolve().parent.parent / "data" / "news_cache.json"

FF_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
]
TV_URL = "https://economic-calendar.tradingview.com/events"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
HEADERS_TV = {"Origin": "https://www.tradingview.com", "User-Agent": "Mozilla/5.0"}

# the releases that actually move a funded account's equity curve
TIER1 = re.compile(
    r"(Federal Funds Rate|FOMC Statement|FOMC Press Conference|FOMC Minutes"
    r"|Non-Farm Employment Change|Average Hourly Earnings|Unemployment Rate"
    r"|\bCPI\b|Core CPI|\bPPI\b|Core PPI|Core PCE|PCE Price Index"
    r"|Retail Sales|Core Retail Sales|Advance GDP|\bGDP\b"
    r"|ISM Manufacturing PMI|ISM Services PMI"
    r"|Treasury Currency Report)", re.I)

# Talking heads, not data. "FOMC Member Barkin Speaks" is a yellow-folder
# non-event that was crowding out the releases that actually print a number.
# Note this deliberately does NOT match "FOMC Press Conference" or
# "FOMC Statement" — those are scheduled policy events, not an appearance.
SPEECH = re.compile(r"\b(speaks|speech|testifies|testimony|remarks|talks)\b", re.I)

IMPACT_RANK = {"Holiday": 0, "Low": 1, "Medium": 2, "High": 3}

FF_POLL_SEC = 900       # calendar barely changes; 15 min is plenty
TV_POLL_SEC = 60        # actuals need to be fresh
TV_POLL_HOT_SEC = 15    # ...much fresher near a release


def _num(x):
    try:
        return float(str(x).replace("%", "").replace(",", "").replace("K", "")
                     .replace("M", "").replace("B", "").strip())
    except (TypeError, ValueError):
        return None


FF_CAL_URL = "https://www.forexfactory.com/calendar"
HEADERS_FF_PAGE = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}


def _ff_days(html):
    """Pull the `days:` array out of FF's embedded calendarComponentStates blob.

    The blob is JavaScript, not JSON -- its outer keys are unquoted -- but the
    days array itself is valid JSON, so it is sliced out by bracket matching
    rather than parsed as a whole.
    """
    i = html.index("calendarComponentStates")
    j = html.index("days:", i) + len("days:")
    while html[j].isspace():
        j += 1
    if html[j] != "[":
        raise ValueError("days: is not an array")
    depth, k = 0, j
    while k < len(html):
        if html[k] == "[":
            depth += 1
        elif html[k] == "]":
            depth -= 1
            if depth == 0:
                return json.loads(html[j:k + 1])
        k += 1
    raise ValueError("unterminated days array")


# Revision qualifiers. Stripped as whole TOKENS, never as substrings -- "est"
# inside "interest" would otherwise turn "Fed Interest Rate" into "Fed Inter
# Rate". Token-level keeps that safe without needing word-boundary escapes.
QUALIFIERS = {"prelim", "prel", "preliminary", "advance", "adv", "final",
              "flash", "revised", "revision", "est", "estimate",
              "1st", "2nd", "3rd", "first", "second", "third"}

TITLE_ALIASES = {
    # FF stem            -> TV stem  (only where the STEM itself differs)
    "gdpqoq":                  "gdpgrowthrateqoq",
    "gdp":                     "gdpgrowthrateqoq",
    "nonfarmemploymentchange": "nonfarmpayrolls",
    "federalfundsrate":        "fedinterestratedecision",
    "corecpimom":              "coreinflationratemom",
    "corecpiyoy":              "coreinflationrateyoy",
    "cpimom":                  "inflationratemom",
    "cpiyoy":                  "inflationrateyoy",
    "coreretailsalesmom":      "retailsalesexautosmom",
}


def _norm(title):
    """Loose key so 'Core CPI m/m' matches TV's 'Core CPI MoM'.

    Revision qualifiers are dropped so the preliminary, second-estimate and
    final prints of one series share a key -- on the calendar they are the same
    row published three times, and FF names it "Prelim GDP Price Index q/q"
    where TV names it "GDP Price Index QoQ 2nd Est".
    """
    t = (title or "").lower()
    t = t.replace("m/m", "mom").replace("y/y", "yoy").replace("q/q", "qoq")
    toks = [x for x in re.split("[^a-z0-9]+", t) if x and x not in QUALIFIERS]
    return "".join(toks)


def _alias(key):
    """Every key this title might be published under, best guess first."""
    return [key, TITLE_ALIASES[key]] if key in TITLE_ALIASES else [key]


class NewsFeed(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="prop-news")
        self.lock = threading.RLock()
        self.events = []
        self.exclude_speeches = True   # overridden from settings each snapshot
        self.min_impact = "High"
        self.last_ff = 0.0
        self.last_tv = 0.0
        self.error = None
        self._ff_cache = {}
        self._actuals = {}
        self._stop = threading.Event()
        self._load()

    # ---------------- persistence ----------------
    def _load(self):
        try:
            data = json.loads(STATE.read_text(encoding="utf-8"))
            self.events = data.get("events", [])
            self.last_ff = data.get("last_ff", 0.0)
            self._actuals = data.get("actuals", {})
        except (OSError, ValueError):
            pass

    def _save(self):
        try:
            STATE.parent.mkdir(parents=True, exist_ok=True)
            STATE.write_text(json.dumps({
                "events": self.events, "last_ff": self.last_ff,
                "actuals": self._actuals}), encoding="utf-8")
        except OSError:
            pass

    # ---------------- fetchers ----------------
    def _fetch_ff(self):
        changed = False
        for url in FF_URLS:
            try:
                r = requests.get(url, headers=HEADERS, timeout=20)
                r.raise_for_status()
                batch = []
                for e in r.json():
                    try:
                        ts = datetime.fromisoformat(e["date"]).timestamp()
                    except (ValueError, KeyError, TypeError):
                        continue
                    title = e.get("title", "")
                    batch.append({
                        "ts": ts,
                        "title": title,
                        "currency": e.get("country", ""),
                        "impact": e.get("impact", ""),
                        "forecast": e.get("forecast", ""),
                        "previous": e.get("previous", ""),
                        "tier1": bool(TIER1.search(title)),
                        "speech": bool(SPEECH.search(title)),
                        "key": _norm(title),
                    })
                self._ff_cache[url] = batch
                changed = True
                if url == FF_URLS[0]:
                    self.last_ff = time.time()
            except Exception as ex:
                # the next-week feed 404s until FF publishes it — not an error
                if url == FF_URLS[0] or "404" not in str(ex):
                    self.error = f"FF fetch failed: {ex}"
        if changed:
            merged = [e for u in FF_URLS for e in self._ff_cache.get(u, [])]
            merged.sort(key=lambda x: x["ts"])
            with self.lock:
                self.events = merged
            self.error = None
            self._save()

    def _fetch_ff_actuals(self):
        """Actuals from ForexFactory ITSELF, which is where they belong.

        The free ff_calendar_*.json feed carries only title/impact/forecast/
        previous -- there is no `actual` key in it at all. The calendar PAGE
        does carry it, in an embedded state blob, under FF's own titles. That
        last part is the real win: both this and the schedule come from FF, so
        the titles are byte-identical and no cross-source title matching is
        needed. TV stays as a fallback for whatever this misses.
        """
        r = requests.get(FF_CAL_URL, headers=HEADERS_FF_PAGE, timeout=25)
        r.raise_for_status()
        n = 0
        for day in _ff_days(r.text):
            for e in day.get("events", []):
                act = (e.get("actual") or "").strip()
                if not act:
                    continue
                ts = e.get("dateline")
                if not ts:
                    continue
                self._actuals[f"{_norm(e.get('name'))}@{int(ts)}"] = {
                    "actual": act,
                    "actual_num": _num(act),
                    "better_worse": e.get("actualBetterWorse"),
                    "revision": (e.get("revision") or "").strip() or None,
                    "source": "forexfactory",
                }
                n += 1
        self.last_tv = time.time()
        return n

    def _fetch_tv(self):
        """Best-effort actuals. Never fatal — the calendar works without it."""
        now = datetime.now(timezone.utc)
        params = {
            "from": (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "to": (now + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "countries": "US",
        }
        r = requests.get(TV_URL, headers=HEADERS_TV, timeout=20, params=params)
        r.raise_for_status()
        for ev in r.json().get("result", []):
            if ev.get("actual") is None:
                continue
            try:
                ts = datetime.fromisoformat(
                    ev["date"].replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            self._actuals.setdefault(f"{_norm(ev.get('title'))}@{int(ts)}", {
                "actual": ev.get("actual"),
                "forecast": ev.get("forecast"),
                "previous": ev.get("previous"),
                "source": "tradingview",
            })
        self.last_tv = time.time()
        self._save()

    def _match_actual(self, e):
        """TV's actual for an FF row: same key (or a known alias), time +-5 min."""
        for key in _alias(e["key"]):
            for offset in range(-300, 301, 60):
                hit = self._actuals.get(f"{key}@{int(e['ts']) + offset}")
                if hit:
                    return hit
        return None

    # ---------------- loop ----------------
    def run(self):
        while not self._stop.is_set():
            try:
                if time.time() - self.last_ff > FF_POLL_SEC:
                    self._fetch_ff()
                if time.time() - self.last_tv > self._tv_interval():
                    # ForexFactory FIRST: same source as the schedule, so its
                    # titles match ours exactly and no cross-source aliasing is
                    # involved. TradingView only fills what FF did not carry --
                    # it writes with setdefault, so an FF value always wins.
                    ff_ok = False
                    try:
                        self._fetch_ff_actuals()
                        ff_ok = True
                        self.actuals_source = "forexfactory"
                    except Exception:
                        self.actuals_source = None
                    try:
                        self._fetch_tv()
                        if not ff_ok:
                            self.actuals_source = "tradingview"
                    except Exception:
                        pass   # actuals are enrichment, never break the calendar
            except Exception:
                self.error = traceback.format_exc(limit=2)
            self._stop.wait(10)

    def refresh_now(self, min_gap=15):
        """Manual refresh: re-pull the calendar and the actuals right now (rate-limited)."""
        with self.lock:
            if time.time() - getattr(self, "_manual_at", 0) < min_gap:
                return False
            self._manual_at = time.time()
        try:
            self._fetch_ff()
        except Exception:
            self.error = traceback.format_exc(limit=2)
        try:
            self._fetch_ff_actuals()
        except Exception:
            pass
        try:
            self._fetch_tv()
        except Exception:
            pass
        return True

    def _tv_interval(self):
        nxt = self.next_event(within_sec=1800)
        return TV_POLL_HOT_SEC if nxt else TV_POLL_SEC

    def stop(self):
        self._stop.set()

    # ---------------- queries ----------------
    def _red_usd(self):
        """USD releases worth reacting to.

        Keeps red-folder (High) events, plus orange (Medium) ones that are
        tier-1 by name — Retail Sales is Medium on ForexFactory but moves the
        dollar hard. Drops yellow (Low) entirely, and drops speeches unless
        re-enabled, because "FOMC Member X Speaks" prints no number and was
        burying the releases that do.
        """
        min_rank = IMPACT_RANK.get(self.min_impact, 3)
        with self.lock:
            out = []
            for e in self.events:
                if e["currency"] != "USD":
                    continue
                if self.exclude_speeches and e.get("speech"):
                    continue
                rank = IMPACT_RANK.get(e["impact"], 0)
                if rank >= min_rank or (e["tier1"] and rank >= 2):
                    out.append(e)
            return out

    def upcoming(self, limit=15, hours=168):
        now = time.time()
        out = []
        for e in sorted(self._red_usd(), key=lambda x: x["ts"]):
            if e["ts"] < now - 60 or e["ts"] > now + hours * 3600:
                continue
            out.append(playbook.annotate(
                {**e, "in_sec": int(e["ts"] - now), "actual": None}))
            if len(out) >= limit:
                break
        return out

    def recent(self, limit=8, hours=48):
        now = time.time()
        out = []
        for e in sorted(self._red_usd(), key=lambda x: x["ts"], reverse=True):
            if e["ts"] > now - 60 or e["ts"] < now - hours * 3600:
                continue
            act = self._match_actual(e)
            row = {**e, "in_sec": int(e["ts"] - now),
                   "actual": act["actual"] if act else None}
            if act and act["actual"] is not None:
                a, f = _num(act["actual"]), _num(act.get("forecast") or e["forecast"])
                row["surprise"] = round(a - f, 3) if (a is not None and f is not None) else None
            out.append(playbook.annotate(row))
            if len(out) >= limit:
                break
        return out

    def _enrich(self, e, now):
        """Attach the actual + surprise once a release has printed."""
        row = {**e, "in_sec": int(e["ts"] - now), "released": e["ts"] <= now,
               "actual": None, "surprise": None}
        act = self._match_actual(e)
        if act and act["actual"] is not None:
            row["actual"] = act["actual"]
            a = _num(act["actual"])
            f = _num(act.get("forecast") or e["forecast"])
            if a is not None and f is not None:
                row["surprise"] = round(a - f, 3)
        return playbook.annotate(row)

    def today(self, limit=20):
        """Everything red-folder/tier-1 in the LOCAL calendar day, released or not.

        Local, not UTC+3: these rows sit next to a clock the user reads, and the
        times rendered beside them are local. The daily-loss reset is the only
        thing that runs on platform time.
        """
        now = time.time()
        midnight = datetime.now().replace(hour=0, minute=0, second=0,
                                          microsecond=0).timestamp()
        out = [self._enrich(e, now) for e in sorted(self._red_usd(),
                                                    key=lambda x: x["ts"])
               if midnight <= e["ts"] < midnight + 86400]
        return out[:limit]

    def next_event(self, within_sec=None):
        now = time.time()
        for e in sorted(self._red_usd(), key=lambda x: x["ts"]):
            if e["ts"] <= now:
                continue
            if within_sec is not None and e["ts"] - now > within_sec:
                return None
            return {**e, "in_sec": int(e["ts"] - now)}
        return None

    def blackout(self, before_min=15, after_min=15):
        """Are we inside a high-impact USD window right now?

        Spreads blow out and stops slip through the floor in these minutes —
        which is how a 5% daily loss limit gets breached on a 1% position.
        """
        now = time.time()
        for e in self._red_usd():
            start = e["ts"] - before_min * 60
            end = e["ts"] + after_min * 60
            if start <= now <= end:
                return {"active": True, "event": e["title"],
                        "ts": e["ts"], "in_sec": int(e["ts"] - now),
                        "until_sec": int(end - now),
                        "phase": "before" if now < e["ts"] else "after"}
        return {"active": False}

    def snapshot(self, before_min=15, after_min=15,
                 exclude_speeches=True, min_impact="High"):
        self.exclude_speeches = bool(exclude_speeches)
        self.min_impact = min_impact if min_impact in IMPACT_RANK else "High"
        return {
            "upcoming": self.upcoming(),
            "recent": self.recent(),
            "today": self.today(),
            "next": self.next_event(),
            "blackout": self.blackout(before_min, after_min),
            "last_fetch": self.last_ff,
            "last_actuals": self.last_tv,
            "stale": (time.time() - self.last_ff) > 3 * FF_POLL_SEC,
            "error": self.error,
            "exclude_speeches": self.exclude_speeches,
            "min_impact": self.min_impact,
            "sheet": playbook.SHEET,
            "source": "ForexFactory weekly calendar + TradingView actuals",
        }


feed = NewsFeed()
