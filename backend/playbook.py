"""What a release means for the dollar and gold.

The standard reaction map:

    NFP           strong -> USD up,  gold down    weak -> USD down, gold up
    CPI           high   -> USD up,  gold down    low  -> USD down, gold up
    FOMC rates    up     -> USD up,  gold down    down -> USD down, gold up
    Unemployment  high   -> USD DOWN, gold UP     low  -> USD up,   gold down

The mechanism behind all four rows is the same: anything that makes the Fed
more likely to keep rates HIGH lifts the dollar and real yields, and gold —
which pays no yield — falls. Anything dovish does the reverse.

The catch is that "higher number" is not always hawkish. Most releases are
POSITIVE polarity (a bigger print is dollar-strong), but a handful are
INVERTED: unemployment rate and jobless claims going UP is bad news for the
economy, dovish for the Fed, and therefore dollar-NEGATIVE. That is the row
people misread, and it is why polarity is stored per event rather than assumed.

HOW MUCH TO TRUST IT: the news-desk study in this repo found only LARGE
surprises were tradeable — small beats and misses were indistinguishable from
noise once costs were paid. The direction below is the textbook reaction, not a
promise, and a 0.1 beat is not the same event as a 0.5 beat.
"""
import re

# (pattern, polarity) — polarity +1: a higher actual is dollar-POSITIVE
#                      polarity -1: a higher actual is dollar-NEGATIVE
POLARITY = [
    # --- inverted first, so "Unemployment Rate" never matches a generic rule ---
    (r"unemployment rate", -1),
    (r"unemployment claims|jobless claims|continuing claims", -1),
    (r"challenger job cuts", -1),
    # --- the standard, higher = hawkish = dollar up ---
    (r"non-?farm employment change|non-?farm payroll|\bnfp\b", +1),
    (r"adp non-?farm", +1),
    (r"average hourly earnings", +1),
    (r"federal funds rate|fomc statement|interest rate decision", +1),
    (r"core cpi|\bcpi\b", +1),
    (r"core ppi|\bppi\b", +1),
    (r"core pce|pce price index", +1),
    (r"core retail sales|retail sales", +1),
    (r"advance gdp|\bgdp\b", +1),
    (r"ism (manufacturing|services) pmi|flash (manufacturing|services) pmi", +1),
    (r"philly fed|empire state", +1),
    (r"cb consumer confidence|uom consumer sentiment", +1),
    (r"jolts", +1),
    (r"durable goods", +1),
    (r"industrial production", +1),
]

LABEL = {1: "up", -1: "down"}


def polarity(title):
    """+1 if a higher print is dollar-positive, -1 if inverted, None if unmapped."""
    t = (title or "").lower()
    for pat, pol in POLARITY:
        if re.search(pat, t):
            return pol
    return None


def _num(x):
    if x is None:
        return None
    try:
        return float(str(x).replace("%", "").replace(",", "").replace("K", "")
                     .replace("M", "").replace("B", "").strip())
    except (TypeError, ValueError):
        return None


def expectation(title):
    """What to watch for BEFORE the print lands."""
    pol = polarity(title)
    if pol is None:
        return None
    if pol > 0:
        return {
            "polarity": "normal",
            "higher": {"usd": "up", "gold": "down"},
            "lower": {"usd": "down", "gold": "up"},
            "note": "A bigger number is hawkish — dollar up, gold down.",
        }
    return {
        "polarity": "inverted",
        "higher": {"usd": "down", "gold": "up"},
        "lower": {"usd": "up", "gold": "down"},
        "note": ("INVERTED — a bigger number is bad news, so it is dovish: "
                 "dollar down, gold up."),
    }


def reaction(title, actual, forecast, previous=None):
    """What the print actually meant, once the number is out."""
    pol = polarity(title)
    a = _num(actual)
    f = _num(forecast)
    if f is None:
        f = _num(previous)          # no forecast: compare against last month
    if pol is None or a is None or f is None:
        return None

    surprise = round(a - f, 4)
    if abs(surprise) < 1e-9:
        return {"surprise": 0.0, "usd": "flat", "gold": "flat",
                "strength": "in line",
                "note": "Printed in line with expectations — little to trade."}

    beat = surprise > 0
    hawkish = (beat and pol > 0) or ((not beat) and pol < 0)

    # magnitude relative to the forecast, so a 0.1 miss on 0.2 reads as large
    rel = abs(surprise) / abs(f) if f else 0.0
    if rel >= 0.5 or abs(surprise) >= 2:
        strength = "large"
    elif rel >= 0.15:
        strength = "moderate"
    else:
        strength = "small"

    return {
        "surprise": surprise,
        "beat": beat,
        "hawkish": hawkish,
        "usd": "up" if hawkish else "down",
        "gold": "down" if hawkish else "up",
        "strength": strength,
        "inverted": pol < 0,
        "note": (
            f"{'Beat' if beat else 'Missed'} by {abs(surprise):g}"
            + (" — but this release is INVERTED, so that is "
               f"{'hawkish' if hawkish else 'dovish'}" if pol < 0 else "")
            + f". {'Dollar up, gold down.' if hawkish else 'Dollar down, gold up.'}"
            + ("" if strength == "large" else
               "  A {} surprise is close to noise — this repo's own news-desk "
               "backtest only found an edge on LARGE ones.".format(strength))
        ),
    }


def annotate(event):
    """Attach expectation + reaction to one calendar row."""
    out = dict(event)
    out["expect"] = expectation(event.get("title"))
    out["reaction"] = reaction(event.get("title"), event.get("actual"),
                               event.get("forecast"), event.get("previous"))
    return out


# the cheat-sheet itself, for a reference card in the UI
SHEET = [
    {"event": "NFP (Non-Farm Payrolls)", "high": "Strong", "low": "Weak",
     "high_usd": "up", "high_gold": "down", "inverted": False},
    {"event": "CPI (inflation)", "high": "High CPI", "low": "Low CPI",
     "high_usd": "up", "high_gold": "down", "inverted": False},
    {"event": "FOMC / Fed Funds Rate", "high": "Rates up", "low": "Rates down",
     "high_usd": "up", "high_gold": "down", "inverted": False},
    {"event": "Unemployment Rate", "high": "High", "low": "Low",
     "high_usd": "down", "high_gold": "up", "inverted": True},
]
