"""Market condition check: is this instrument worth trading right now?

Answers three questions from live bars:
  1. Is there VOLUME — is anyone actually trading this instrument right now?
  2. Is it TRENDING or CHOPPING — chop is where stops get picked off in both
     directions and a correct directional view still loses money.
  3. Is the SPREAD worth paying — a spread that eats a third of the average
     candle makes any short-horizon edge negative before you start.

Metrics (all computed here, nothing imported):
  ATR          average true range — the size of a typical candle
  ADX          trend strength; <20 is directionless, >25 is a real trend
  Choppiness   range-fill index; >61.8 = consolidation, <38.2 = trending
  Efficiency   Kaufman ratio: net move / total path walked. 1.0 = straight
               line, near 0 = lots of movement going nowhere
  Volume       tick volume against its own recent average (caveat below)
  Spread/ATR   what the round trip costs relative to a normal candle

BACKTESTED 2026-08-18 — see BACKTEST_FINDINGS.md. 299,085 evaluations, 5
symbols, Feb 2024 to Aug 2026. The result was NEGATIVE on both counts:

  * The +DI/-DI long/short bias was directionally WRONG on every symbol
    (47.7-48.8%, z -4.8 to -8.9). It has been REMOVED, not tuned.
  * The GO/CAUTION/AVOID verdict had no edge once forward moves were
    normalised by ATR (median GO/AVOID 0.77-0.97x, every symbol below 1.0).
    The apparent edge in raw price terms was just "GO periods have higher
    ATR" — the verdict was re-describing volatility, not forecasting it.

So this module now DESCRIBES the current regime and makes no claim about what
happens next. There is no trade recommendation here, because the data does not
support one. Use it for position sizing and for judging whether a move is large
enough to clear costs — nothing more.

Tick-volume caveat: for FX and CFDs, MT5's volume is a TICK COUNT (how many
price updates arrived), not contracts traded. It tracks activity well and
liquidity only loosely. real_volume exists on some exchange-traded symbols and
is reported separately when the broker populates it.
"""
import math
from datetime import datetime, timezone

from . import mt5_client as mt5c

# conventional defaults, not fitted to anything in this repo
CHOP_HIGH = 61.8          # above this: consolidating
CHOP_LOW = 38.2           # below this: trending
ADX_TREND = 25.0
ADX_WEAK = 20.0
ER_TREND = 0.35
ER_CHOP = 0.20
VOL_THIN = 0.60           # under 60% of average bar volume = thin
SPREAD_EXPENSIVE = 0.15   # spread over 15% of ATR


def _true_ranges(bars):
    out = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        out.append(max(h - l, abs(h - pc), abs(l - pc)))
    return out


def atr(bars, period=14):
    tr = _true_ranges(bars)
    if len(tr) < period:
        return None
    return sum(tr[-period:]) / period


def choppiness(bars, period=14):
    """100 * log10(sum(TR) / range) / log10(period).

    High when price covers a lot of ground inside a narrow range, which is the
    definition of chop.
    """
    if len(bars) < period + 1:
        return None
    tr = _true_ranges(bars)[-period:]
    window = bars[-period:]
    rng = max(b["high"] for b in window) - min(b["low"] for b in window)
    total = sum(tr)
    if rng <= 0 or total <= 0:
        return None
    return 100.0 * math.log10(total / rng) / math.log10(period)


def adx(bars, period=14):
    """Wilder ADX with +DI/-DI. Returns (adx, plus_di, minus_di)."""
    if len(bars) < period * 2 + 1:
        return None, None, None
    plus_dm, minus_dm, trs = [], [], []
    for i in range(1, len(bars)):
        up = bars[i]["high"] - bars[i - 1]["high"]
        dn = bars[i - 1]["low"] - bars[i]["low"]
        plus_dm.append(up if (up > dn and up > 0) else 0.0)
        minus_dm.append(dn if (dn > up and dn > 0) else 0.0)
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))

    def wilder(series):
        s = sum(series[:period])
        out = [s]
        for v in series[period:]:
            s = s - s / period + v
            out.append(s)
        return out

    tr_s, p_s, m_s = wilder(trs), wilder(plus_dm), wilder(minus_dm)
    dxs = []
    for t, p, m in zip(tr_s, p_s, m_s):
        if t <= 0:
            continue
        pdi, mdi = 100 * p / t, 100 * m / t
        denom = pdi + mdi
        if denom > 0:
            dxs.append(100 * abs(pdi - mdi) / denom)
    if len(dxs) < period:
        return None, None, None
    adx_val = sum(dxs[:period]) / period
    for dx in dxs[period:]:
        adx_val = (adx_val * (period - 1) + dx) / period
    t, p, m = tr_s[-1], p_s[-1], m_s[-1]
    pdi = 100 * p / t if t > 0 else None
    mdi = 100 * m / t if t > 0 else None
    return adx_val, pdi, mdi


def efficiency_ratio(bars, period=20):
    """Kaufman: net displacement divided by the total path walked."""
    if len(bars) < period + 1:
        return None
    window = bars[-(period + 1):]
    net = abs(window[-1]["close"] - window[0]["close"])
    path = sum(abs(window[i]["close"] - window[i - 1]["close"])
               for i in range(1, len(window)))
    if path <= 0:
        return None
    return net / path


def volume_profile(bars, recent=5, base=40):
    """Current activity against its own recent norm, from tick counts."""
    vols = [b.get("volume") or 0 for b in bars]
    if len(vols) < base + recent or not any(vols):
        return None
    cur = sum(vols[-recent:]) / recent
    ref = sum(vols[-(base + recent):-recent]) / base
    if ref <= 0:
        return None
    real = [b.get("real_volume") or 0 for b in bars]
    return {
        "recent_avg": round(cur, 1),
        "baseline_avg": round(ref, 1),
        "ratio": round(cur / ref, 2),
        "last_bar": vols[-1],
        "has_real_volume": any(real),
        "real_last_bar": real[-1] if any(real) else None,
    }


def session_now():
    """Which FX session is live. Descriptive only — see the module caveat."""
    h = datetime.now(timezone.utc).hour
    names = []
    if 0 <= h < 9:
        names.append("Tokyo")
    if 7 <= h < 16:
        names.append("London")
    if 12 <= h < 21:
        names.append("New York")
    if not names:
        return {"names": ["off-hours"], "overlap": False, "liquid": False,
                "label": "Off-hours (after the NY close)"}
    overlap = "London" in names and "New York" in names
    return {
        "names": names, "overlap": overlap,
        "liquid": overlap or "London" in names or "New York" in names,
        "label": " + ".join(names) + (" overlap" if overlap else ""),
    }


def resolve_symbol(name):
    """Map a generic name onto THIS broker's actual symbol.

    Gold is XAUUSD on FundingPips-Trial, XAUUSD+ on FundingPips-SIM1 AND on
    Vantage, XAUUSDz on Exness. The suffix varies by SERVER, not just by
    broker. Hardcoding one produced "not enough history (0 bars)" on the
    others, which reads like a dead market rather than a naming mismatch.
    """
    if mt5c.rates(name, "M15", 3):
        return name
    clean = "".join(ch for ch in name.upper() if ch.isalnum())
    if len(clean) >= 6:
        for cand in mt5c.resolve_pair(clean[:3], clean[3:6]):
            if cand != name and mt5c.rates(cand, "M15", 3):
                return cand
    for cand in mt5c.all_symbol_names():
        u = "".join(ch for ch in cand.upper() if ch.isalnum())
        if u.startswith(clean) and cand != name and mt5c.rates(cand, "M15", 3):
            return cand
    return name


def analyze(symbol, timeframe="M15", bars=150, data=None, info=None):
    """Full condition read for one symbol on one timeframe.

    `data`/`info` exist so a backtest can feed historical slices through the
    EXACT code the live panel runs — testing a re-implementation would prove
    nothing about what the dashboard actually shows.
    """
    if data is None:
        symbol = resolve_symbol(symbol)
        data = mt5c.rates(symbol, timeframe, bars)
    if not data or len(data) < 60:
        raise ValueError(
            f"not enough {timeframe} history for {symbol} "
            f"({0 if not data else len(data)} bars) — is the market open?")
    if info is None:
        info = mt5c.symbol_info(symbol)
    if info is None:
        raise ValueError(f"unknown symbol {symbol}")

    a = atr(data, 14)
    a_long = atr(data, 50)
    chop = choppiness(data, 14)
    adx_v, pdi, mdi = adx(data, 14)
    er = efficiency_ratio(data, 20)
    vol = volume_profile(data)
    # float noise: bid/ask subtraction yields e.g. 0.18000000000029104
    spread = (round(info["spread"], info["digits"])
              if info["spread"] is not None else None)
    price = data[-1]["close"]
    sess = session_now()

    signals = []

    def sig(code, label, state, detail):
        signals.append({"code": code, "label": label, "state": state,
                        "detail": detail})

    # --- trend vs chop ---
    if chop is not None:
        if chop > CHOP_HIGH:
            sig("chop", "Choppiness", "bad",
                f"{chop:.0f} — above {CHOP_HIGH}, price is filling a range "
                "rather than going anywhere")
        elif chop < CHOP_LOW:
            sig("chop", "Choppiness", "good",
                f"{chop:.0f} — below {CHOP_LOW}, directional")
        else:
            sig("chop", "Choppiness", "warn",
                f"{chop:.0f} — between {CHOP_LOW} and {CHOP_HIGH}, no clear regime")

    if adx_v is not None:
        if adx_v >= ADX_TREND:
            sig("adx", "Trend strength (ADX)", "good",
                f"{adx_v:.0f} — a real trend is present"
                + (f", {'buyers' if pdi > mdi else 'sellers'} in control"
                   if pdi is not None and mdi is not None else ""))
        elif adx_v < ADX_WEAK:
            sig("adx", "Trend strength (ADX)", "bad",
                f"{adx_v:.0f} — below {ADX_WEAK:.0f}, there is no trend to trade")
        else:
            sig("adx", "Trend strength (ADX)", "warn",
                f"{adx_v:.0f} — a trend may be forming but is not established")

    if er is not None:
        if er >= ER_TREND:
            sig("er", "Efficiency", "good",
                f"{er:.2f} — {er * 100:.0f}% of the movement was net progress")
        elif er < ER_CHOP:
            sig("er", "Efficiency", "bad",
                f"{er:.2f} — only {er * 100:.0f}% of the movement went "
                "anywhere; the rest was back and forth")
        else:
            sig("er", "Efficiency", "warn", f"{er:.2f} — middling")

    # --- volume ---
    if vol:
        if vol["ratio"] < VOL_THIN:
            sig("volume", "Tradable volume", "bad",
                f"{vol['ratio']:.2f}x its recent average — thin. Fills slip and "
                "levels are unreliable when nobody else is here")
        elif vol["ratio"] > 1.5:
            sig("volume", "Tradable volume", "good",
                f"{vol['ratio']:.2f}x its recent average — busy")
        else:
            sig("volume", "Tradable volume",
                "warn" if vol["ratio"] < 0.85 else "good",
                f"{vol['ratio']:.2f}x its recent average — normal")
    else:
        sig("volume", "Tradable volume", "warn",
            "the broker returns no usable volume for this symbol")

    # --- cost ---
    spread_pct = (spread / a * 100) if (a and spread is not None and a > 0) else None
    if spread_pct is not None:
        if spread_pct > SPREAD_EXPENSIVE * 100:
            sig("spread", "Spread cost", "bad",
                f"the spread is {spread_pct:.0f}% of one average candle — every "
                "trade starts a long way behind")
        elif spread_pct > 7:
            sig("spread", "Spread cost", "warn",
                f"the spread is {spread_pct:.0f}% of an average candle")
        else:
            sig("spread", "Spread cost", "good",
                f"the spread is {spread_pct:.0f}% of an average candle")

    # --- volatility regime ---
    atr_ratio = (a / a_long) if (a and a_long and a_long > 0) else None
    if atr_ratio is not None:
        if atr_ratio < 0.6:
            sig("vol_regime", "Volatility", "warn",
                f"range is {atr_ratio:.2f}x its longer average — compressed, so "
                "moves are small relative to costs")
        elif atr_ratio > 1.8:
            sig("vol_regime", "Volatility", "warn",
                f"range is {atr_ratio:.2f}x its longer average — expanded, so "
                "size down; your usual stop is now tight")
        else:
            sig("vol_regime", "Volatility", "good",
                f"range is {atr_ratio:.2f}x its longer average — normal")

    sig("session", "Session", "good" if sess["liquid"] else "warn",
        sess["label"] + ("" if sess["liquid"] else " — the thinnest hours"))

    # --- verdict ---
    bad = [s for s in signals if s["state"] == "bad"]
    warn = [s for s in signals if s["state"] == "warn"]
    good = [s for s in signals if s["state"] == "good"]
    score = round(100 * (len(good) + 0.5 * len(warn)) / max(len(signals), 1))

    codes = {s["code"] for s in bad}
    # one chop measure can misfire; two agreeing is a regime call
    confirmed_chop = len(codes & {"chop", "adx", "er"}) >= 2

    # Descriptive labels only. An earlier version returned go/caution/avoid;
    # the backtest showed that recommendation had no predictive value, so the
    # wording no longer tells anyone what to do.
    if "spread" in codes:
        regime, headline = "ranging", (
            "The spread is a large slice of a normal candle here, so a "
            "short-horizon move has to be big to clear costs.")
    elif confirmed_chop:
        regime, headline = "ranging", (
            "Range-bound. Two or more measures agree price is covering ground "
            "without net progress.")
    elif len(bad) >= 2:
        regime, headline = "ranging", "Several conditions read as inactive."
    elif bad or len(warn) >= 3:
        regime, headline = "mixed", (
            "Mixed signals — no clear regime in either direction.")
    else:
        regime, headline = "trending", (
            "Directional: a trend is present, there is activity, and the "
            "spread is small relative to the candle.")

    return {
        "symbol": symbol, "timeframe": timeframe, "price": price,
        "bars": len(data), "asof": data[-1]["time"],
        "metrics": {
            "atr": round(a, info["digits"]) if a else None,
            "atr_long": round(a_long, info["digits"]) if a_long else None,
            "atr_ratio": round(atr_ratio, 2) if atr_ratio else None,
            "atr_pct_price": round(a / price * 100, 3) if (a and price) else None,
            "adx": round(adx_v, 1) if adx_v else None,
            "plus_di": round(pdi, 1) if pdi else None,
            "minus_di": round(mdi, 1) if mdi else None,
            "choppiness": round(chop, 1) if chop else None,
            "efficiency": round(er, 2) if er else None,
            "spread": spread,
            "spread_pct_atr": round(spread_pct, 1) if spread_pct else None,
            "volume": vol,
        },
        "session": sess,
        "signals": signals,
        "score": score,
        "regime": regime,
        "verdict": regime,        # legacy key, same value
        "headline": headline,
        # NOTE: no directional bias is returned. +DI/-DI was backtested at
        # 47.7-48.8% across 189,269 signals — worse than a coin flip on every
        # symbol. Re-adding it would be re-adding a measured anti-edge.
        "di_dominant": ("+DI" if (pdi or 0) > (mdi or 0) else "-DI"),
    }


def analyze_multi(symbol, timeframes=("M5", "M15", "H1")):
    """The same read across several timeframes.

    Chop on M5 inside a clean H1 trend is a different situation from chop
    everywhere, and the single-timeframe answer cannot tell them apart.
    """
    symbol = resolve_symbol(symbol)
    out, errors = [], []
    for tf in timeframes:
        try:
            out.append(analyze(symbol, tf))
        except ValueError as e:
            errors.append({"timeframe": tf, "error": str(e)})
    if not out:
        raise ValueError(errors[0]["error"] if errors else "no data")

    verdicts = [r["regime"] for r in out]
    if verdicts.count("ranging") >= 2:
        overall = "ranging"
    elif "trending" in verdicts and "ranging" not in verdicts:
        overall = "trending"
    elif "trending" not in verdicts and "ranging" in verdicts:
        overall = "ranging"
    else:
        overall = "mixed"

    breakdown = ", ".join(f"{r['timeframe']} {r['regime']}" for r in out)

    # Take the headline from a timeframe that actually voted the overall
    # verdict, highest timeframe first. Borrowing M15's "tradable" wording
    # under an AVOID badge reads as a contradiction.
    speaker = next((r for r in reversed(out) if r["regime"] == overall), out[-1])
    headline = f"{speaker['headline']} ({breakdown})"

    return {
        "symbol": symbol, "overall": overall,
        "headline": headline,
        "breakdown": breakdown,
        "driver": speaker["timeframe"],
        "regime": overall,
        "timeframes": out, "errors": errors,
    }
