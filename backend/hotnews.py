"""Hot News: a live headline wire, like tradefuse's "Hot News" page.

Three kinds of headline, merged into one time-ordered list:

  * **News wires** -- free RSS feeds (Al Jazeera, Anadolu, Yonhap, TASS, BBC, CNBC,
    ForexLive, FXStreet, central banks, Federal Register, White House...). Each feed
    has a default category; strong central-bank words in a title override it.
  * **Data** -- economic releases from the TradingView calendar as soon as the
    actual prints ("US Central Bank Balance Sheet (Nov/04): 6.748T (previous 6.746T)").
  * **Markets** -- fast moves on the desk's own MT5 prices
    ("USD/CHF falls 0.25% to 0.8146 in five minutes").

A headline is HOT when it is market-moving: a big-move/war/sanctions/rate keyword,
a high-importance data print, a central-bank decision, or a fast price move.

The poller starts on the first /api/hotnews request and idles after 15 minutes
without one, so a desk nobody is looking at does not hit 25 feeds a minute.
Everything is cached to <data dir>/hotnews_cache.json (last 3 days).

**Squawk + alerts** (2026-11-09: "Al Arabiya sources: Washington has allowed uranium enrichment
inside Iran to 3.67%" moved the S&P / DXY at 14:38 New York and no free wire carried it):
  * FinancialJuice's public RSS (a real-time squawk) is polled by ONE desk -- the alerts desk,
    by default the one with the tunnel (Main) -- about once a minute, backing off on HTTP 429.
    It shares the raw feed in data/financialjuice.xml so the other desks show it without
    hitting the rate limit.
  * The alerts desk never idles: every new HOT squawk / fast move / big data print / central-bank
    decision is written to data/news_alerts.json, which every desk's page polls to show it in the
    "Breaking" strip at the top of ANY page and beep (the desk-wide mute still wins).
  * News is NOT sent to Discord (2026-11-10, user: "I want it in the desk"). HOTNEWS_DISCORD=1
    turns the Discord copy back on; the tunnel link still goes to Discord as before.
"""
import concurrent.futures as cf
import email.utils
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import database as db

KEEP_SEC = 3 * 86400
FEED_EVERY = 90          # seconds between polls of one RSS feed
DATA_EVERY = 120         # calendar releases
MOVE_EVERY = 20          # MT5 fast-move scan
IDLE_AFTER = 15 * 60

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/130 Safari/537.36",
      "Accept": "application/rss+xml, application/xml, text/xml, */*"}

# (source, url, default category, state media?)
FEEDS = [
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", "Geopolitics", False),
    ("Anadolu", "https://www.aa.com.tr/en/rss/default?cat=guncel", "Geopolitics", True),
    ("Yonhap", "https://en.yna.co.kr/RSS/news.xml", "Geopolitics", False),
    ("TASS", "https://tass.com/rss/v2.xml", "Geopolitics", True),
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "Geopolitics", False),
    ("Guardian", "https://www.theguardian.com/world/rss", "Geopolitics", False),
    ("DW", "https://rss.dw.com/rdf/rss-en-all", "Geopolitics", False),
    ("France 24", "https://www.france24.com/en/rss", "Geopolitics", False),
    ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", "Markets", False),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "Markets", False),
    ("CNBC Markets", "https://www.cnbc.com/id/20910258/device/rss/rss.html", "Markets", False),
    ("MarketWatch", "https://feeds.marketwatch.com/marketwatch/topstories/", "Markets", False),
    ("ForexLive", "https://www.forexlive.com/feed/news", "Markets", False),
    ("FXStreet", "https://www.fxstreet.com/rss/news", "Markets", False),
    ("Investing.com", "https://www.investing.com/rss/news_1.rss", "Markets", False),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", "Markets", False),
    ("OilPrice", "https://oilprice.com/rss/main", "Markets", False),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml", "Central banks", False),
    ("ECB", "https://www.ecb.europa.eu/rss/press.html", "Central banks", False),
    ("Bank of England", "https://www.bankofengland.co.uk/rss/news", "Central banks", False),
    ("Federal Register", "https://www.federalregister.gov/api/v1/documents.rss?"
                         "conditions%5Btype%5D%5B%5D=PRESDOCU&conditions%5Btype%5D%5B%5D=RULE",
     "Government", False),
    ("White House", "https://www.whitehouse.gov/news/feed/", "Government", False),
]
CATEGORIES = ["Data", "Central banks", "Government", "Geopolitics", "Markets", "Other"]

# ---- FinancialJuice squawk + alerts ----
SHARED_DIR = Path(__file__).resolve().parent.parent / "data"   # one folder for ALL desks (same code)
FJ_SRC = "FinancialJuice"
FJ_URL = "https://www.financialjuice.com/feed.ashx?xy=rss"
FJ_EVERY = 60            # it answered HTTP 429 to two requests within a minute: poll gently
FJ_MAX_EVERY = 600       # back-off ceiling after repeated 429s
FJ_SHARED = SHARED_DIR / "financialjuice.xml"
FJ_SHARED_FRESH = 600    # a non-alerts desk shows the shared copy while it is this fresh
ALERTS_FILE = SHARED_DIR / "news_alerts.json"
ALERT_MAX_AGE = 15 * 60  # never push / beep a headline older than this (restart, backfill)
ALERT_KEEP = 100
ALERT_SOURCES = {FJ_SRC, "Markets"}            # the fast ones; slow RSS wires are not pushed
ALERT_CATEGORIES = {"Data", "Central banks"}   # their HOT items are rare and market-moving
_fj = {"every": FJ_EVERY}
_push = {"fail_logged": 0.0}

CB_WORDS = re.compile(
    r"\b(fed|fomc|powell|ecb|lagarde|boe|bank of england|bailey|boj|bank of japan|ueda|rba|"
    r"snb|pboc|rate (?:cut|hike|decision)|cuts? rates|raises? rates|hikes? rates|"
    r"interest rates?|monetary policy|central bank)\b", re.I)
HOT_WORDS = re.compile(
    r"\b(attack(?:s|ed)?|missiles?|drones?|air ?strikes?|strikes? on|war\b|invasion|invades?|"
    r"nuclear|explosions?|blasts?|killed|sanctions?|tariffs?|ceasefire|truce|emergency|"
    r"rate (?:cut|hike)|cuts? rates|raises? rates|hikes? rates|bank rate|default|crash(?:es)?|"
    r"plunges?|plummets?|tumbles?|soars?|surges?|spikes?|record (?:high|low)|halts?|collapse|"
    r"breaking|urgent|coup|assassinat\w*|shoot(?:ing|s)|hostages?|evacuat\w*|shot down|shoots down|"
    r"opec|intervention|shutdown|impeach\w*|resign(?:s|ation)?)\b", re.I)
DROP_TITLES = re.compile(r"^\(EDITORIAL|^Top headlines in major|^\(LEAD\) ?$", re.I)
DATA_NOISE = re.compile(r"\b(USDA|Export Sales|MBA|Bid-to-Cover|Allotted|Ethanol|Heating Oil|Distillate|"
                        r"Refinery|Product Imports|Rfg|ARM|Points|Cushing|Gasoline Production|"
                        r"Crude Oil (?:Exports|Imports)|Exports Sales|Car Registrations)\b", re.I)
COOL_WORDS = re.compile(r"\b(editorial|opinion|analysis|podcast|live blog|video|in pictures|"
                        r"photos?|quiz|review|how to|what to know|explainer)\b", re.I)

_lock = threading.Lock()
_items = {}          # id -> item
_feed_state = {}     # source -> {"ok": bool, "at": ts, "n": int, "err": str}
_last_req = {"t": 0.0}
_thread = {"t": None}
_next = {}           # job -> next run ts
_moves_last = {}     # symbol -> ts of last move headline
_loaded = {"v": False}
_titles = {}         # normalised title -> ts (same story from two feeds is shown once)


def _cache_path():
    return db.DB_PATH.parent / "hotnews_cache.json"


def _load():
    if _loaded["v"]:
        return
    _loaded["v"] = True
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
        cut = time.time() - KEEP_SEC
        for it in data.get("items", []):
            if it.get("ts", 0) >= cut:
                _items[it["id"]] = it
    except (OSError, ValueError):
        pass


def _save():
    try:
        with _lock:
            items = sorted(_items.values(), key=lambda x: -x["ts"])
        _cache_path().write_text(json.dumps({"items": items}), encoding="utf-8")
    except OSError:
        pass


def _hid(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8", "ignore")).hexdigest()[:16]


def _clean(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    s = (s.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
         .replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", s).strip()


def _parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except ValueError:
        return None


def _classify(title, default):
    if default in ("Geopolitics", "Markets", "Other") and CB_WORDS.search(title):
        return "Central banks"
    return default


def _is_hot(title, cat):
    if title.upper().startswith("(URGENT)"):
        return True
    if COOL_WORDS.search(title):
        return False
    try:                                   # anything that moves the Nasdaq bias (AI regulation, AI selloff...)
        from . import newsbias
        bear, bull = newsbias._score(title)
        if bear or bull:
            return True
    except Exception:  # noqa: BLE001
        pass
    if HOT_WORDS.search(title):
        return True
    return cat == "Central banks" and bool(re.search(r"\b(decision|announces?|statement|minutes)\b", title, re.I))


def _norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()[:120]


def _add(item):
    nt = _norm_title(item["title"])
    with _lock:
        if item["id"] in _items:
            return False
        seen = _titles.get(nt)
        if seen is not None and abs(seen - item["ts"]) < 12 * 3600:
            return False
        _items[item["id"]] = item
        _titles[nt] = item["ts"]
        return True


# ---- jobs ---------------------------------------------------------------------
def _fetch_feed(src, url, cat, state):
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=12).read()
        root = ET.fromstring(raw)
    except Exception as e:  # noqa: BLE001 -- one bad feed must not stop the others
        _feed_state[src] = {"ok": False, "at": time.time(), "n": 0, "err": f"{type(e).__name__}"}
        return 0
    return _ingest(src, root, cat, state)


def _ingest(src, root, cat, state, strip=None):
    entries = (root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
               or root.findall(".//{http://purl.org/rss/1.0/}item"))
    now, cut, n = time.time(), time.time() - KEEP_SEC, 0
    for e in entries[:80]:
        title = link = date = ""
        for ch in e:
            tag = ch.tag.split("}")[-1]
            if tag == "title" and not title:
                title = _clean(ch.text)
            elif tag == "link" and not link:
                link = (ch.text or ch.get("href") or "").strip()
            elif tag in ("pubDate", "date", "published", "updated") and not date:
                date = ch.text or ""
        if strip:
            title = strip.sub("", title).strip()
        if not title or DROP_TITLES.search(title):
            continue
        ts = _parse_date(date) or now
        if ts < cut:
            continue
        ts = min(ts, now)
        c = _classify(title, cat)
        hot = _is_hot(title, c)
        if src == FJ_SRC and not hot:
            # squawks such as "Al Arabiya sources: ... uranium enrichment inside Iran ..." carry no
            # war word; the Iran / war classifier is what catches them
            try:
                from . import geoalerts
                hot = bool(geoalerts.classify_geo(title)[0])
            except Exception:  # noqa: BLE001
                pass
        if _add({"id": _hid(src, link or title), "ts": ts, "title": title, "source": src,
                 "category": c, "link": link, "hot": hot, "state": state}):
            n += 1
    _feed_state[src] = {"ok": True, "at": now, "n": len(entries), "err": None}
    return n


FJ_PREFIX = re.compile(r"^FinancialJuice:\s*", re.I)


def alerts_on():
    """True on the ONE desk that polls FinancialJuice, never idles and pushes alerts.
    HOTNEWS_ALERTS=1/0 decides; unset = the desk with the tunnel (Main: every other desk's .bat
    sets TUNNEL=false)."""
    v = (os.environ.get("HOTNEWS_ALERTS") or "").strip().lower()
    if v:
        return v in ("1", "true", "yes", "on")
    return (os.environ.get("TUNNEL") or "").strip().lower() != "false"


def _fetch_fj():
    """FinancialJuice squawk. The alerts desk fetches it (gently, backing off on 429) and shares the
    raw feed; every other desk reads that shared copy instead of hitting the rate limit."""
    now = time.time()
    if alerts_on():
        try:
            raw = urllib.request.urlopen(urllib.request.Request(FJ_URL, headers=UA), timeout=12).read()
            root = ET.fromstring(raw)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                _fj["every"] = min(FJ_MAX_EVERY, _fj["every"] * 2)
            _feed_state[FJ_SRC] = {"ok": False, "at": now, "n": 0,
                                   "err": f"HTTP {e.code}" + (f" (rate-limited, next try in {_fj['every']}s)"
                                                              if e.code == 429 else "")}
            return 0
        except Exception as e:  # noqa: BLE001
            _feed_state[FJ_SRC] = {"ok": False, "at": now, "n": 0, "err": type(e).__name__}
            return 0
        _fj["every"] = max(FJ_EVERY, _fj["every"] // 2)      # recover within minutes after a back-off
        try:
            SHARED_DIR.mkdir(parents=True, exist_ok=True)
            tmp = FJ_SHARED.with_suffix(".tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, FJ_SHARED)
        except OSError:
            pass
        return _ingest(FJ_SRC, root, "Markets", False, strip=FJ_PREFIX)
    try:
        if now - FJ_SHARED.stat().st_mtime > FJ_SHARED_FRESH:
            _feed_state[FJ_SRC] = {"ok": False, "at": now, "n": 0, "err": "Main desk not sharing it"}
            return 0
        root = ET.fromstring(FJ_SHARED.read_bytes())
    except (OSError, ET.ParseError):
        _feed_state[FJ_SRC] = {"ok": False, "at": now, "n": 0, "err": "Main desk not sharing it"}
        return 0
    return _ingest(FJ_SRC, root, "Markets", False, strip=FJ_PREFIX)


def _is_alert(it):
    return bool(it.get("hot")) and (it.get("source") in ALERT_SOURCES or it.get("category") in ALERT_CATEGORIES)


def _read_alerts():
    try:
        d = json.loads(ALERTS_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("items"), list) else {"seq": 0, "items": []}
    except (OSError, ValueError):
        return {"seq": 0, "items": []}


def _gold_tag(it):
    """What the headline means for gold: it['gold'] = 'up' / 'down' / 'mixed' / None, it['gold_why']."""
    try:
        from . import goldbias
        g = goldbias.classify(it)
    except Exception:  # noqa: BLE001
        g = None
    it["gold"], it["gold_why"] = (g["dir"], g["why"]) if g else (None, None)
    return it


def alerts_since(after=None):
    """Shared alert list for the page's beep: {"seq": newest, "items": [...newer than `after`]},
    each with what it means for gold (worked out here, so older alerts get it too)."""
    d = _read_alerts()
    items = d["items"] if after is None else [a for a in d["items"] if a.get("seq", 0) > after]
    return {"seq": d.get("seq", 0), "items": [_gold_tag(dict(a)) for a in items[-20:]]}


def _hhmm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def discord_on():
    """News goes to the desk only; Discord gets it only when HOTNEWS_DISCORD is set on."""
    return os.environ.get("HOTNEWS_DISCORD", "").strip().lower() in ("1", "true", "yes", "on")


def _discord(items):
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not hook or not discord_on():
        return
    lines, size = [], 0
    for it in items:
        t = it["title"].replace("@", "@​")                 # never a ping, whatever a headline says
        line = f"\U0001F534 **{_hhmm(it['ts'])}** {t} — *{it['source']}*"
        if size + len(line) > 1900:
            break
        lines.append(line)
        size += len(line) + 1
    payload = {"username": "Hot News", "content": "\n".join(lines), "allowed_mentions": {"parse": []}}
    try:
        req = urllib.request.Request(hook, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "trading-desk-hotnews/1.0"})
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:  # noqa: BLE001
        if time.time() - _push["fail_logged"] > 600:
            _push["fail_logged"] = time.time()
            db.log_event("news_alert_push_failed", f"Hot News: Discord push failed ({type(e).__name__})",
                         severity="warning")


def _alert_new():
    """Alerts desk only: publish every new HOT fast headline once to the desks (shared list + event
    log); Discord only if HOTNEWS_DISCORD is on."""
    now = time.time()
    with _lock:
        fresh = sorted((it for it in _items.values() if not it.get("pushed") and _is_alert(it)
                        and now - it["ts"] <= ALERT_MAX_AGE), key=lambda x: x["ts"])
        for it in fresh:
            it["pushed"] = True
    if not fresh:
        return 0
    d = _read_alerts()
    seq = int(d.get("seq") or 0)
    for it in fresh:
        seq += 1
        d["items"].append({"seq": seq, "id": it["id"], "ts": it["ts"], "title": it["title"],
                           "source": it["source"], "category": it.get("category"),
                           "currency": it.get("currency"), "move": it.get("move")})
        db.log_event("news_alert", f"{it['title']} ({it['source']})", severity="warning")
    d["seq"], d["items"] = seq, d["items"][-ALERT_KEEP:]
    try:
        SHARED_DIR.mkdir(parents=True, exist_ok=True)
        tmp = ALERTS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, ALERTS_FILE)
    except OSError:
        pass
    _discord(fresh)
    return len(fresh)


PREFIX_UNITS = {"$", "€", "£", "¥", "A$", "C$", "NZ$", "HK$", "S$", "R$", "CHF"}


def _fmt_val(v, unit, scale):
    if v is None:
        return None
    s = f"{v:,.3f}".rstrip("0").rstrip(".") if isinstance(v, float) else f"{v:,}"
    if unit == "%":
        return f"{s}{scale or ''}%"
    if unit in PREFIX_UNITS:
        neg = s.startswith("-")
        return f"{'-' if neg else ''}{unit}{s.lstrip('-')}{scale or ''}"
    return f"{s}{scale or ''}{(' ' + unit) if unit else ''}"


COUNTRY = {"US": "United States", "EU": "Euro Area", "GB": "United Kingdom", "JP": "Japan",
           "CN": "China", "CA": "Canada", "AU": "Australia", "NZ": "New Zealand",
           "CH": "Switzerland", "DE": "Germany", "FR": "France", "IT": "Italy", "ES": "Spain",
           "MX": "Mexico", "BR": "Brazil", "IN": "India", "RU": "Russia", "TR": "Turkey",
           "KR": "South Korea", "SE": "Sweden", "NO": "Norway", "PL": "Poland", "ZA": "South Africa",
           "SG": "Singapore", "HK": "Hong Kong", "TW": "Taiwan", "ID": "Indonesia", "PH": "Philippines",
           "CZ": "Czech Republic", "HU": "Hungary", "AT": "Austria", "NL": "Netherlands", "IE": "Ireland",
           "DK": "Denmark", "FI": "Finland", "BE": "Belgium", "PT": "Portugal", "GR": "Greece",
           "IL": "Israel", "SA": "Saudi Arabia", "AE": "UAE", "CL": "Chile", "CO": "Colombia",
           "AR": "Argentina", "TH": "Thailand", "MY": "Malaysia", "VN": "Vietnam"}


def _fetch_data():
    """Calendar releases whose actual has printed, from the TradingView calendar."""
    from . import econcal
    now = datetime.now(timezone.utc)
    try:
        evs = econcal.fetch(now - timedelta(days=2), now + timedelta(hours=1))
    except Exception:  # noqa: BLE001
        _feed_state["Calendar"] = {"ok": False, "at": time.time(), "n": 0, "err": "fetch failed"}
        return 0
    n = 0
    for e in evs:
        if e.get("actual") is None or e.get("ts", 0) > time.time():
            continue
        if e.get("importance", 1) < 2 and (e.get("country") not in ("US", "EU", "GB", "JP", "CN", "CA", "AU",
                                                                    "CH", "DE", "NZ")
                                          or DATA_NOISE.search(e.get("title") or "")):
            continue        # minor prints: only the majors, and not the sub-index noise
        country = COUNTRY.get(e.get("country"), e.get("country") or "")
        per = f" ({e['period_short']})" if e.get("period_short") else ""
        val = _fmt_val(e["actual"], e.get("unit"), e.get("scale"))
        prev = _fmt_val(e.get("previous"), e.get("unit"), e.get("scale"))
        fc = e.get("forecast_txt") or _fmt_val(e.get("forecast"), e.get("unit"), e.get("scale"))
        title = f"{country} {e['title']}{per}: {val}"
        extra = [f"forecast {fc}"] if fc else []
        if prev:
            extra.append(f"previous {prev}")
        if extra:
            title += f" ({', '.join(extra)})"
        if _add({"id": _hid("cal", e.get("id")), "ts": e["ts"], "title": title, "source": "Calendar",
                 "category": "Data", "link": "", "hot": e.get("importance", 1) >= 3,
                 "state": False, "currency": e.get("currency")}):
            n += 1
    _feed_state["Calendar"] = {"ok": True, "at": time.time(), "n": len(evs), "err": None}
    return n


# symbol (generic) -> (label, threshold % in 5 minutes)
MOVERS = [("XAUUSD", "Gold", 0.35), ("EURUSD", "EUR/USD", 0.20), ("GBPUSD", "GBP/USD", 0.22),
          ("USDJPY", "USD/JPY", 0.22), ("USDCHF", "USD/CHF", 0.22), ("AUDUSD", "AUD/USD", 0.25),
          ("USDCAD", "USD/CAD", 0.20), ("NAS100", "Nasdaq 100", 0.45), ("US500", "S&P 500", 0.40),
          ("USOUSD", "WTI crude", 0.80), ("BTCUSD", "Bitcoin", 1.20)]
_resolved = {}


ALIASES = {"US500": ["US500", "SP500", "SPX500", "US500CASH"], "NAS100": ["NAS100", "US100", "USTEC", "NDX100"],
           "USOUSD": ["USOUSD", "XTIUSD", "USOIL", "WTI", "CLOIL"]}
_names = {"at": 0.0, "list": []}


def _cheap_resolve(gen, mt5c):
    """This broker's name for a generic symbol by NAME matching only (XAUUSD -> XAUUSD+,
    NAS100 -> NAS100.r). The full market.resolve_symbol probes candidates one by one with
    rate requests (and adds each to Market Watch), which stalled the desk for a minute."""
    if time.time() - _names["at"] > 3600 or not _names["list"]:
        _names["list"] = mt5c.all_symbol_names() or []
        _names["at"] = time.time()
    clean = lambda s: "".join(ch for ch in s.upper() if ch.isalnum())
    for want in ALIASES.get(gen, [gen]):
        exact = [n for n in _names["list"] if clean(n) == want]
        near = [n for n in _names["list"] if clean(n).startswith(want) and len(clean(n)) <= len(want) + 3]
        for cand in exact + sorted(near, key=len):
            if mt5c.rates(cand, "M1", 3):
                return cand
    return ""


def _scan_moves():
    from . import mt5_client as mt5c
    if not mt5c.is_connected():
        return 0
    n, now = 0, time.time()
    for gen, label, thr in MOVERS:
        sym = _resolved.get(gen)
        if sym is None:
            sym = _cheap_resolve(gen, mt5c)
            _resolved[gen] = sym
        if not sym:
            continue
        bars = mt5c.rates(sym, "M1", 7) or []
        if len(bars) < 6:
            continue
        last, base = bars[-1]["close"], bars[-6]["close"]
        if not base:
            continue
        chg = (last - base) / base * 100
        if abs(chg) < thr or now - _moves_last.get(gen, 0) < 20 * 60:
            continue
        _moves_last[gen] = now
        digits = 2 if last > 100 else (3 if last > 20 else 4)
        title = (f"{label} {'rises' if chg > 0 else 'falls'} {abs(chg):.2f}% to "
                 f"{last:,.{digits}f} in five minutes")
        if _add({"id": _hid("move", gen, int(now // 60)), "ts": now, "title": title,
                 "source": "Markets", "category": "Markets", "link": "", "hot": True,
                 "state": False, "move": round(chg, 3)}):
            n += 1
    return n


def _prune():
    cut = time.time() - KEEP_SEC
    with _lock:
        for k in [k for k, v in _items.items() if v["ts"] < cut]:
            del _items[k]


def _loop():
    pool = cf.ThreadPoolExecutor(8)
    # the alerts desk never idles: alerts must arrive while nobody has a page open
    while alerts_on() or time.time() - _last_req["t"] < IDLE_AFTER:
        now, added = time.time(), 0
        due = [f for f in FEEDS if now >= _next.get(f[0], 0)]
        for f in due:
            _next[f[0]] = now + FEED_EVERY
        fj_due = now >= _next.get("_fj", 0)
        if fj_due:
            _next["_fj"] = now + (_fj["every"] if alerts_on() else 30)
        if due or fj_due:
            fut = pool.submit(_fetch_fj) if fj_due else None
            added += sum(pool.map(lambda f: _fetch_feed(*f), due))
            if fut:
                try:
                    added += fut.result(timeout=30)
                except Exception:  # noqa: BLE001
                    pass
                if alerts_on():                 # a 429 just doubled the interval: apply it now
                    _next["_fj"] = time.time() + _fj["every"]
        if now >= _next.get("_data", 0):
            _next["_data"] = now + DATA_EVERY
            added += _fetch_data()
        if now >= _next.get("_moves", 0):
            _next["_moves"] = now + MOVE_EVERY
            try:
                added += _scan_moves()
            except Exception:  # noqa: BLE001
                pass
        if added:
            _prune()
            if alerts_on():
                try:
                    _alert_new()
                except Exception:  # noqa: BLE001 -- an alert failure must not stop the wire
                    pass
            _save()
        time.sleep(5)
    pool.shutdown(wait=False)
    _thread["t"] = None


def start():
    """Called at desk start: the alerts desk runs the wire from boot, not from the first page view.
    Items already cached are marked as pushed, so a restart never re-sends old alerts."""
    if not alerts_on():
        return
    _load()
    with _lock:
        for it in _items.values():
            it["pushed"] = True
    _ensure_running()


def _ensure_running():
    _last_req["t"] = time.time()
    if _thread["t"] is None or not _thread["t"].is_alive():
        _load()
        t = threading.Thread(target=_loop, daemon=True, name="hotnews")
        _thread["t"] = t
        t.start()


def snapshot(hours=48):
    _ensure_running()
    cut = time.time() - max(1, min(hours, 72)) * 3600
    with _lock:
        items = sorted((v for v in _items.values() if v["ts"] >= cut), key=lambda x: -x["ts"])
    # tag each headline for the NAS100 section: bear / bull / None (scored once, then cached)
    try:
        from . import newsbias
        for it in items:
            if it.get("nasv") != 5:              # re-tag when the NAS100 / Iran / war / gold rules change
                it["nasv"] = 5
                _gold_tag(it)
                try:
                    from . import geoalerts
                    it["iran"], it["geo"] = geoalerts.classify_geo(it["title"])   # level, 'Iran' / 'War'
                except Exception:  # noqa: BLE001
                    it["iran"], it["geo"] = None, None
                if it.get("source") in newsbias.SKIP_SOURCES and not it["title"].lower().startswith("nasdaq"):
                    it["nas"] = None
                else:
                    bear, bull = newsbias._score(it["title"])
                    b, u = sum(w for _, w in bear), sum(w for _, w in bull)
                    it["nas"] = "bear" if b > u else "bull" if u > b else ("mixed" if b else None)
                    if it.get("source") == "Markets" and it["title"].lower().startswith("nasdaq"):
                        it["nas"] = "bull" if " rises " in it["title"] else "bear"
    except Exception:  # noqa: BLE001
        pass
    return {"items": items[:1500], "categories": CATEGORIES,
            "feeds": {k: v for k, v in sorted(_feed_state.items())},
            "live": any(v.get("ok") and time.time() - v.get("at", 0) < 300 for v in _feed_state.values())}
