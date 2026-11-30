"""Geopolitical alerts: major IRAN and WAR headlines from the Hot News wire become dashboard banners.

Iran and war news move oil and gold fast. Two topics:

  * IRAN -- a headline ABOUT Iran (Iran / Tehran / IRGC / Khamenei / Hormuz / Qeshm ... near the
    start, or right next to the action word) with an escalation word (strike, missile, drone,
    tankers, Hormuz, nuclear, blockade...) or a de-escalation word (talks, deal, ceasefire,
    sanctions...). Background mentions ("BoE hikes ... since the Iran war") are skipped.
  * WAR -- any other conflict: a real military ACTION (missile, airstrike, attack on, invasion,
    shelling, drone strike, shot down, nuclear test, mobilisation...) tied to a conflict theatre
    (Russia/Ukraine, Israel/Gaza/Lebanon/Hezbollah, Houthis/Red Sea/Yemen, Syria, China/Taiwan,
    North Korea, India/Pakistan, NATO...). Political talk without an action is skipped.

Banners last 3 hours from the headline; at most 3 at once (Iran first, then newest). They ride
the same banner + sound + voice path as the market alerts, so the snooze / dismiss menu applies.
"""
import re
import time

from . import database as db
from . import hotnews

IRAN = re.compile(r"\b(iran\w*|tehran|irgc|khamenei|pezeshkian|araghchi|hormuz|qeshm|bandar abbas|"
                  r"isfahan|natanz|fordow|kharg)\b", re.I)
DANGER = re.compile(r"\b(war live|attack\w*|strikes?|struck|missiles?|drones?|downed|downs|shot down|bomb\w*|"
                    r"explosions?|blasts?|killed|dead|destroy\w*|destruction|nuclear|enrich\w*|uranium|"
                    r"blockade|tankers?|seiz\w*|clos(?:e|es|ed|ure)|mines?|retaliat\w*|escalat\w*|invad\w*|"
                    r"troops|assassinat\w*|legitimate target|ultimatum)\b", re.I)
WARN = re.compile(r"\b(sanction\w*|ceasefire|truce|talks|deal|negotiat\w*|warns?|threat\w*|iaea|"
                  r"red line|emergency)\b", re.I)
BACKGROUND = re.compile(r"\b(since|amid|after|over|during|against|blam\w+|on)\s+(the\s+)?(trump'?s\s+|us-?\s*)?"
                        r"iran(ian)? war\b", re.I)

THEATRE = re.compile(
    r"\b(russia\w*|moscow|kremlin|putin|ukrain\w*|kyiv|kiev|kharkiv|odesa|zelensk\w*|donbas\w*|crimea\w*|"
    r"israel\w*|idf|gaza\w*|hamas|hezbollah|lebanon|lebanese|beirut|west bank|houthi\w*|yemen\w*|red sea|"
    r"syria\w*|damascus|iraq\w*|baghdad|china|chinese|beijing|taiwan\w*|pla\b|north korea\w*|pyongyang|"
    r"kim jong|india\w*|pakistan\w*|kashmir|nato|pentagon|us forces|u\.s\. forces|us military|warships?|"
    r"venezuela\w*|sudan\w*|serbia|kosovo|armenia\w*|azerbaijan\w*|baltic|poland|finland)\b", re.I)
WAR_ACTION = re.compile(
    r"\b(missiles? (?:attack|strike|hit|barrage|launch|salvo|fired)\w*|(?:fires?|fired|launch(?:es|ed)?) .{0,25}missiles?|"
    r"ballistic missile (?:launch|test)|air ?strikes?|airstrikes?|strikes? (?:on|against|in|hit)|struck|attack(?:s|ed)? (?:on|by)|"
    r"invasion|invad\w*|shell(?:ing|ed|s)|bombard\w*|bomb(?:ing|ed|s)|drone (?:attack|strike)s?|drones? (?:hit|struck)|"
    r"shot down|downs? .{0,20}(?:jet|drone|plane|aircraft)|declares? war|war (?:breaks|erupts)|nuclear (?:test|strike|weapon)|"
    r"mobili[sz]\w*|troops (?:cross|enter|mass)|(?<!charm )offensive|counter-?offensive|killed in|dead in|casualt\w*|"
    r"explosions? (?:at|in|hit)|blasts? (?:at|in|hit)|naval clash|ships? (?:attacked|hit|seized)|"
    r"seiz\w* (?:ship|tanker|vessel)|retaliat\w* (?:with|against|by) (?:strike|attack|missile)\w*|"
    r"ceasefire (?:collapses|broken|violat\w*))\b", re.I)
COOL = re.compile(r"\b(analysis|opinion|explainer|podcast|in pictures|photos?|editorial|review|interview|anniversary|"
                  r"film|book|museum|memorial|remember\w*|history|has (?:the )?right to|supply|supplies|deliver\w*|"
                  r"sell\w*|sale|contract|purchase|exports?|plans to)\b", re.I)
WINDOW = 3 * 3600
MAX_BANNERS = 3

_logged = set()


def classify(title):
    """Iran level ('danger' / 'warning' / None) for one headline."""
    m = IRAN.search(title)
    if not m or re.match(r"^\s*continuation of\b", title, re.I):   # routine Federal Register renewals
        return None
    if BACKGROUND.search(title) and not re.search(r"\b(attack|strike|missile|drone|tanker|hormuz)\w*", title, re.I):
        return None
    near = title[max(0, m.start() - 60): m.end() + 80]
    about = m.start() < 45 or bool(DANGER.search(near) or WARN.search(near))
    if not about:
        return None
    if DANGER.search(near) or (m.start() < 45 and DANGER.search(title)):
        return "danger"
    if WARN.search(near):
        return "warning"
    return None


def classify_geo(title):
    """(level, topic) for a headline: topic 'Iran' or 'War', level 'danger'/'warning'; or (None, None)."""
    lvl = classify(title)
    if lvl:
        return lvl, "Iran"
    if COOL.search(title):
        return None, None
    if THEATRE.search(title) and WAR_ACTION.search(title):
        return "danger", "War"
    return None, None


def _key(title):
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"^\((urgent|lead|2nd lead|update)\)\s*", "", title.lower())).strip()[:80]


def geo_alerts(now=None):
    """Banner warnings for major Iran / war headlines in the last 3 hours (from whatever the wire has)."""
    now = now or time.time()
    with hotnews._lock:
        items = [dict(v) for v in hotnews._items.values() if now - v["ts"] <= WINDOW]
    items.sort(key=lambda x: -x["ts"])
    found, seen = [], set()
    for it in items:
        lvl, topic = classify_geo(it["title"])
        if not lvl:
            continue
        k = _key(it["title"])
        if k in seen:
            continue
        seen.add(k)
        found.append((topic, lvl, it))
    found.sort(key=lambda x: (x[0] != "Iran", -x[2]["ts"]))       # Iran first, then newest
    out = []
    for topic, lvl, it in found[:MAX_BANNERS]:
        hhmm = time.strftime("%I:%M %p", time.localtime(it["ts"])).lstrip("0")   # 12-hour, e.g. 7:05 PM
        head = "⚠ IRAN ALERT" if topic == "Iran" else "⚔ WAR ALERT"
        out.append({"level": lvl, "code": f"geo_{topic.lower()}_{it['id']}",
                    "message": f"{head}: {it['title']} — {it['source']}, {hhmm}. "
                               f"Escalation usually lifts oil and gold and weighs on stocks.",
                    "say": f"{topic} alert."})
        if it["id"] not in _logged:
            _logged.add(it["id"])
            try:
                db.log_event(f"geo_{topic.lower()}", f"{topic}: {it['title']} ({it['source']})",
                             severity="danger" if lvl == "danger" else "warning", symbol=topic.upper())
            except Exception:  # noqa: BLE001
                pass
    return out


iran_alerts = geo_alerts        # old name, kept for the monitor


DEESC = re.compile(r"\b(ceasefire|truce|talks|deal|negotiat\w*|de-?escalat\w*|peace|agreement|opens? (?:the )?strait)\b", re.I)


def iran_brief(day_start, prices=None):
    """Today's Iran + war picture for the Hot News section: escalation vs de-escalation headlines,
    the tone of the day, and whether oil and gold are actually moving the way this news pushes them."""
    with hotnews._lock:
        items = [dict(v) for v in hotnews._items.values() if v["ts"] >= day_start]
    items.sort(key=lambda x: -x["ts"])
    rows, seen = [], set()
    esc_n = de_n = 0
    topics = {"Iran": 0, "War": 0}
    for it in items:
        lvl, topic = classify_geo(it["title"])
        if not lvl:
            continue
        k = _key(it["title"])
        if k in seen:
            continue
        seen.add(k)
        de = bool(DEESC.search(it["title"])) and lvl != "danger"
        if de:
            de_n += 1
        else:
            esc_n += 1
        topics[topic] += 1
        rows.append({"ts": it["ts"], "title": it["title"], "source": it["source"], "link": it.get("link"),
                     "level": lvl, "topic": topic, "tone": "de-escalation" if de else "escalation"})
    tone = ("escalation" if esc_n > de_n * 1.5 else "de-escalation" if de_n > esc_n * 1.5 else "mixed") if rows else "quiet"
    check = None
    if prices and tone in ("escalation", "de-escalation"):
        o, g = (prices.get("OIL") or {}).get("pct"), (prices.get("GOLD") or {}).get("pct")
        if o is not None and g is not None:
            up = tone == "escalation"
            agree = sum(1 for v in (o, g) if (v > 0.2 if up else v < -0.2))
            check = "confirms" if agree == 2 else "partly" if agree == 1 else "against"
    return {"count": len(rows), "escalation": esc_n, "de_escalation": de_n, "tone": tone, "topics": topics,
            "headlines": rows[:12], "prices": prices, "price_check": check}
