"""What a headline means for GOLD: up / down / mixed, with the reason in plain words.

The textbook gold reaction, read off one headline (a rule of thumb, not a prediction -- by the time
a headline is out, part of the move may be done, and the next headline can flip it):

  GOLD UP   war / attack / escalation (safe-haven buying), dovish Fed / rate cuts, US yields or the
            dollar falling, cooling inflation / weak US data (cuts sooner), central banks buying
            gold, risk-off / crisis, trade-war fears.
  GOLD DOWN hawkish Fed / more hikes, US yields or the dollar rising, hot inflation / strong US data
            (more hikes), ceasefire / peace deal / de-escalation (safe-haven selling), trade deals.

Gold price lines ("Gold rises 0.40% ... in five minutes") are read directly, and US data prints
use playbook.reaction (actual vs forecast, with the inverted releases such as jobless claims).
Each theme has a weight; a headline that hits both sides with equal weight is "mixed".
"""
import re

from . import geoalerts, playbook

I = re.I

FED = re.compile(r"\b(fed|fed's|fomc|powell|federal reserve|waller|bowman|goolsbee|bostic|kashkari|musalem|"
                 r"hammack|logan|barkin|warsh|hassett|jefferson)\b", I)
OTHER_CB = re.compile(r"\b(ecb|boe|boj|rba|rbnz|snb|boc|rbi|pboc|banxico|riksbank|norges|bank of (england|japan|"
                      r"canada|korea)|lagarde|bailey|ueda)\b", I)
HAWK = re.compile(r"\b(rate hikes?|hikes?|hiking|hawkish|tighten\w*|higher for longer|no rush to cut|"
                  r"pushes? back on (rate )?cuts|rules? out (rate )?cuts)\b", I)
DOVE = re.compile(r"\b(rate cuts?|cuts? (interest )?rates?|cutting|dovish|pivot|eas(?:e|es|ing) policy|"
                  r"hike bets fade|rules? out (rate )?hikes?|no more hikes?|done hiking|end of (the )?hikes|"
                  r"not (\w+ )?hawkish|don'?t want to (slam|crush|hurt))\b", I)
NON_US_YIELDS = re.compile(r"\b(euro|eurozone|bunds?|gilts?|jgbs?|german|uk|british|japan\w*|italian|french|"
                           r"australian|canadian|chinese)\b.{0,15}\b(yields?|bonds?)\b", I)
RATE_FEARS = re.compile(r"\brate[- ]hike (concerns?|fears?|bets|expectations|signals|worries|odds)|"
                        r"\bmore (rate )?hikes\b", I)

YIELDS = r"(yields?|treasury yields?|10-year|two-year|2-year|30-year|t-notes?)"
UP_VERB = r"(ris\w*|rose|jump\w*|surg\w*|soar\w*|climb\w*|spik\w*|rac\w*|gain\w*|hit\w*|tops?|highest|rall\w*|firm\w*|strengthen\w*)"
DN_VERB = r"(fall\w*|fell|drop\w*|slid\w*|slide|tumbl\w*|sink\w*|sank|eas\w*|retreat\w*|dip\w*|lowest|plung\w*|slump\w*|weaken\w*)"
DOLLAR = r"(dollar|greenback|dxy|dollar index|buck)\b(?!-)"     # not "dollar-denominated"
OTHER_DOLLAR = re.compile(r"\b(australian|canadian|new zealand|nz|hong kong|singapore|taiwan\w*|aussie|kiwi) dollar", I)
US_DOLLAR = re.compile(r"\b(us dollar|u\.s\. dollar|greenback|dxy|usd\b(?!/))", I)
GEO_NOISE = re.compile(r"\b(cyber\w*|court|trial|sentenc\w*|lawsuit|film|book|museum|anniversary)\b", I)

RULES = [
    # (name, direction, weight, pattern, why)  -- direction +1 gold up, -1 gold down
    ("yields up", -1, 1.5, re.compile(rf"\b{YIELDS}\b.{{0,40}}\b{UP_VERB}|\bbonds? (sell-?off|slump|rout)", I),
     "yields rising"),
    ("yields down", +1, 1.5, re.compile(rf"\b{YIELDS}\b.{{0,40}}\b{DN_VERB}|\bbonds? rall\w*", I), "yields falling"),
    ("dollar up", -1, 1.5, re.compile(rf"\b{DOLLAR}\b.{{0,30}}\b{UP_VERB}|\b(strong|stronger|firm) {DOLLAR}\b", I),
     "stronger dollar"),
    ("dollar down", +1, 1.5, re.compile(rf"\b{DOLLAR}\b.{{0,30}}\b{DN_VERB}|\b(weak|weaker|soft) {DOLLAR}\b", I),
     "weaker dollar"),
    ("hot inflation", -1, 1.5, re.compile(
        r"\b(inflation|cpi|pce|ppi|price pressures?)\b.{0,40}\b(hotter|stronger|higher than|above|accelerat\w*|jump\w*|"
        r"surg\w*|soar\w*|spik\w*|heats? up|sticky|beats?)|\b(hot|hotter|stronger|higher)[- ]than[- ]expected "
        r"(inflation|cpi|pce|ppi)|\bhot (inflation|cpi|pce)\b|\binflation (data|fears?) .{0,20}(fuels?|drives?|stokes?)", I),
     "hot inflation → more hikes"),
    ("cool inflation", +1, 1.5, re.compile(
        r"\b(inflation|cpi|pce|ppi|price pressures?)\b.{0,40}\b(cool\w*|slow\w*|eas\w*|soft\w*|below|undershoot\w*|"
        r"declin\w*|lowest)|\b(soft|softer|cooler|lower|weaker)[- ]than[- ]expected (inflation|cpi|pce|ppi)", I),
     "cooling inflation → cuts sooner"),
    ("strong data", -1, 1.0, re.compile(
        r"\b(payrolls?|nfp|jobs (report|growth|data)|hiring|retail sales|gdp|us economy)\b.{0,40}\b(beat\w*|strong\w*|"
        r"surg\w*|jump\w*|robust|blow-?out|accelerat\w*|smash\w*|tops? (estimates|forecasts))", I),
     "strong US data → more hikes"),
    ("weak data", +1, 1.0, re.compile(
        r"\b(payrolls?|nfp|jobs (report|growth|data)|hiring|retail sales|gdp|us economy)\b.{0,40}\b(miss\w*|weak\w*|"
        r"slump\w*|shrink\w*|contract\w*|slow\w*|plung\w*|disappoint\w*|stall\w*)|\brecession\b|"
        r"\b(jobless|unemployment) claims (rise|jump|surge|climb)\w*|\bmass layoffs?\b", I),
     "weak data → cuts sooner"),
    ("central banks buying", +1, 1.5, re.compile(
        r"\b(central banks?|pboc|people's bank|rbi|reserve bank|national bank)\b.{0,50}\bgold\b.{0,30}\b(buy\w*|"
        r"purchas\w*|add\w*|reserves (rise|climb)|holdings (rise|climb))|\b(central banks?|pboc|people's bank|rbi)\b"
        r".{0,30}\b(buy\w*|bought|add\w*|purchas\w*)\b.{0,25}\bgold|\b(buy\w*|bought|add\w*) .{0,25}\bgold\b.{0,15}"
        r"\breserves?\b|\bgold (purchases|buying) by central banks", I),
     "central banks buying gold"),
    ("risk-off", +1, 1.0, re.compile(
        r"\b(flock|flee|rush)\w* to .{0,25}(safety|havens?|gold)|safe[- ]haven (demand|bid|flows|buying)|\brisk[- ]off\b|"
        r"\b(stocks?|markets?|wall street|global equities)\b.{0,30}\b(crash\w*|plunge\w*|tumbl\w*|rout|sell-?off|"
        r"meltdown|bloodbath)", I),
     "risk-off → haven buying"),
    ("crisis", +1, 1.0, re.compile(
        r"\b(government shutdown|debt ceiling|debt default|sovereign default|banking crisis|bank (run|collapse|failure)s?|"
        r"credit crunch|financial crisis|downgrades? .{0,25}\b(us|u\.s\.|united states) (credit|debt|rating))\b", I),
     "crisis → haven buying"),
    ("trade war", +1, 1.0, re.compile(
        r"\b(tariffs?|trade war)\b.{0,40}\b(hike\w*|rais\w*|impos\w*|escalat\w*|threat\w*|retaliat\w*|slap\w*)|"
        r"\b(new|higher|sweeping) tariffs\b", I),
     "trade-war fears → haven buying"),
    ("trade deal", -1, 1.0, re.compile(r"\b(tariff|trade) (deal|truce|pause|agreement)\b|\b(cuts?|lifts?|scraps?) tariffs\b", I),
     "trade deal → less haven demand"),
    ("shipping attack", +1, 1.5, re.compile(
        r"\b(tankers?|vessels?|ships?|shipping|cargo ship|freighter)\b.{0,40}\b(strike|struck|attack\w*|hit|projectile|"
        r"missile|explosion|blast)|\b(strike|attack\w*|projectile|missile|explosion|drone)\b"
        r".{0,40}\b(tankers?|vessels?|ships?|shipping|cargo ship)\b|\btankers?\b.{0,30}\b(seiz\w*|boarded|hijack\w*)|"
        r"\bseiz\w* .{0,20}\btankers?\b", I),
     "attack on shipping → haven buying"),
    ("escalation", +1, 1.5, re.compile(
        r"\b(send\w*|deploy\w*|dispatch\w*|mobili[sz]\w*) .{0,20}\b(troops|forces|warships?|carriers?|soldiers)\b|"
        r"\bwar (with|against) |\bwiden\w* (the )?war|\bdeclares? war|\b(declares?|impos\w*) martial law|"
        r"\bnuclear (alert|threat|strike)|\bwar (breaks|erupts)", I),
     "conflict widening → haven buying"),
]
# de-escalation: talks / deal / ceasefire / agreed ... unless the same headline says it failed
DEESC = re.compile(r"\b(ceasefire|truce|peace (deal|talks|plan|agreement)|de-?escalat\w*|agreement|deal|"
                   r"agree\w* (to |on )?(a |the )?(ceasefire|truce|deal|talks|peace|terms|end\w*|stop|halt|pause|swap|"
                   r"exchange|release|withdraw\w*|de-?escalat\w*|framework|move toward)|ha(s|ve) agreed\W*$|"
                   r"talks on ending|end(ing)? the war|breakthrough|diplomatic solution|lift\w* sanctions|reopen\w*|"
                   r"(peace|deal) (hopes|bets|optimism)|effectively over|war (is )?over|strikes? unlikely|"
                   r"plays? down (\w+ ){0,3}(escalation|strikes|attacks)|war to end|"
                   r"opens? (?:the )?strait|allow\w* .{0,30}enrich\w*|withdraw\w* (troops|forces)|"
                   r"hostages? (released|freed))", I)
ESCALATE = re.compile(r"\bescalat\w*", I)
FAILED = re.compile(r"\b(rejects?|refus\w*|won'?t|will not|no deal|collaps\w*|walks? out|suspend\w*|halt\w*|breaks? "
                    r"down|broken|violat\w*|fails?|failed|stall\w*|scrap\w*|denies|deny|ends talks|resume war)\b", I)
WAR_CTX = re.compile(r"\b(war|ceasefire|truce|hostages?|military|troops|hamas|hezbollah|houthis?|putin|"
                     r"zelensk\w*|kremlin)\b", I)
THREAT = re.compile(r"\b(warns?|threat\w*|ultimatum|red line|vows? (to )?(retaliat|respond|revenge)\w*)\b", I)
GOLD_PX = re.compile(r"^\s*(?:spot )?gold\b(?! fields| mine)(?:\s+(?:price|prices|futures))?.{0,40}?\b(ris\w*|rose|jump\w*|"
                     r"gain\w*|rall\w*|surg\w*|soar\w*|climb\w*|record|tops?|advanc\w*|firms?|higher|rebound\w*|"
                     r"fall\w*|fell|drop\w*|slid\w*|slide|slips?|tumbl\w*|sink\w*|sank|slump\w*|plung\w*|retreat\w*|dip\w*|"
                     r"declin\w*|lower|loses?|sheds?|eas(?:es|ed|ing)|weaken\w*|retrac\w*)\b", I)
GOLD_UP_WORDS = re.compile(r"^(ris|rose|jump|gain|rall|surg|soar|climb|record|top|advanc|firm|higher|rebound)", I)
CAL = re.compile(r"^(?P<name>.+?): (?P<val>[^()]+?)(?: \((?P<extra>[^()]*)\))?\s*$")
ARROW = {1: "▲", -1: "▼"}


def _calendar(item):
    """US data print -> gold direction from actual vs forecast (playbook.reaction)."""
    if (item.get("currency") or "") != "USD":
        return None
    m = CAL.match(item.get("title") or "")
    if not m:
        return None
    fc = None
    for part in (m.group("extra") or "").split(", "):
        if part.startswith("forecast "):
            fc = part[9:]
    val = m.group("val").strip()
    # only a real surprise counts: no forecast, or a forecast in other units (index level vs a % change,
    # which the calendar sometimes mixes), says nothing about the print
    if not fc or ("%" in fc) != ("%" in val):
        return None
    a, f = playbook._num(val), playbook._num(fc)
    if a is None or f is None or (f and abs(a - f) / abs(f) > 5):
        return None
    r = playbook.reaction(m.group("name"), val, fc)
    if not r or r.get("gold") not in ("up", "down"):
        return None
    d = 1 if r["gold"] == "up" else -1
    w = {"large": 3.0, "moderate": 2.0}.get(r.get("strength"), 1.0)
    word = "above forecast" if r.get("beat") else "below forecast"
    if r.get("inverted"):                               # jobless claims / unemployment: higher is worse news
        word += " (bad news)" if r.get("beat") else " (good news)"
    return [("data", d, w, f"{word} → dollar {'▼' if d > 0 else '▲'}" + ("" if r.get("strength") == "large"
                                                                          else f", {r.get('strength')} surprise"))]


def _themes(title, item):
    hits = []
    if item.get("source") == "Calendar":
        return _calendar(item) or []
    m = GOLD_PX.search(title)
    if m:                                               # the price itself: no need to guess
        d = 1 if GOLD_UP_WORDS.match(m.group(1)) else -1
        return [("gold price", d, 3.0, f"gold already moving {'up' if d > 0 else 'down'}")]
    if item.get("source") == "Markets" and item.get("move") is not None:
        return []                                       # other instruments' five-minute moves: no gold read
    fed = bool(FED.search(title)) and not (OTHER_CB.search(title) and not re.search(r"\bfed\b", title, I))
    if fed and DOVE.search(title):
        hits.append(("dovish Fed", +1, 2.0, "dovish Fed → cuts sooner"))
    elif fed and HAWK.search(title):
        hits.append(("hawkish Fed", -1, 2.0, "hawkish Fed → higher yields"))
    elif RATE_FEARS.search(title) and not OTHER_CB.search(title):
        hits.append(("hawkish Fed", -1, 1.5, "rate-hike fears → higher yields"))
    non_us = NON_US_YIELDS.search(title)
    other_dollar = OTHER_DOLLAR.search(title) and not US_DOLLAR.search(title)
    for name, d, w, pat, why in RULES:
        if name.startswith("yields") and non_us:
            continue                                    # Bund / gilt / JGB yields are not what gold trades off
        if name.startswith("dollar") and other_dollar:
            continue                                    # the Aussie / Canadian dollar is not the US dollar
        if pat.search(title):
            hits.append((name, d, w, why))
    try:
        lvl, topic = (None, None) if GEO_NOISE.search(title) else geoalerts.classify_geo(title)
    except Exception:  # noqa: BLE001
        lvl, topic = None, None
    geo_ctx = topic or geoalerts.IRAN.search(title) or WAR_CTX.search(title)
    if geo_ctx and ESCALATE.search(title) and not any(h[0] == "escalation" for h in hits) \
            and not DEESC.search(title):
        hits.append(("escalation", +1, 1.5, "conflict widening → haven buying"))
    if geo_ctx and DEESC.search(title) and not FAILED.search(title):
        hits = [h for h in hits if h[0] not in ("escalation", "shipping attack")]
        hits.append(("de-escalation", -1, 2.0, "de-escalation → safe-haven selling"))
    elif geo_ctx and DEESC.search(title):              # "ceasefire talks collapse", "Iran rejects deal"
        hits.append(("talks failing", +1, 2.0, "peace hopes fading → safe-haven buying"))
    elif lvl == "danger":
        if not any(h[0] in ("escalation", "shipping attack") for h in hits):
            hits.append(("war", +1, 2.0, "war / attack → safe-haven buying"))
    elif topic and THREAT.search(title):
        hits.append(("tension", +1, 1.0, "rising tension → safe-haven bid"))
    return hits


def classify(item):
    """{'dir': 'up'|'down'|'mixed', 'why': str, 'net': float} for a Hot News item, or None."""
    title = item.get("title") or ""
    hits = _themes(title, item)
    if not hits:
        return None
    up = sum(w for _, d, w, _ in hits if d > 0)
    dn = sum(w for _, d, w, _ in hits if d < 0)
    if up > dn:
        side = [h for h in hits if h[1] > 0]
        return {"dir": "up", "why": " + ".join(dict.fromkeys(h[3] for h in side)), "net": round(up - dn, 1)}
    if dn > up:
        side = [h for h in hits if h[1] < 0]
        return {"dir": "down", "why": " + ".join(dict.fromkeys(h[3] for h in side)), "net": round(up - dn, 1)}
    ups = next(h[3] for h in hits if h[1] > 0)
    dns = next(h[3] for h in hits if h[1] < 0)
    return {"dir": "mixed", "why": f"{ups} (▲) vs {dns} (▼)", "net": 0.0}
