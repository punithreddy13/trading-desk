"""Max Favorable / Adverse Excursion (MFE / MAE) in pips.

MFE = how far the trade ran in your favor at its best point.
MAE = how far it went against you at its worst point.
Both are measured from the entry price over the trade's life, using M1 candle
highs/lows — the actual prices the market TOUCHED, not just the current P&L.

Entry price is folded into both extremes, so both values are always >= 0.

Live positions: extremes are refetched from candles at most every LIVE_TTL
seconds per ticket, and blended with the current price each tick so the number
never lags. Closed trades: computed once and cached in the DB forever.
"""
import time

from . import database as db
from . import mt5_client as mt5c

LIVE_TTL = 15.0          # s between candle refetches for an open position
_live_cache = {}         # ticket -> {"until": ts, "hi": price, "lo": price, "pip": pip}


def _extremes(symbol, start_ts, end_ts):
    """(highest_high, lowest_low) over [start_ts, end_ts], or (None, None)."""
    bars = mt5c.rates_range(symbol, "M1", start_ts, end_ts)
    if not bars:
        return None, None
    return max(b["high"] for b in bars), min(b["low"] for b in bars)


def _pips(symbol, side, entry, hi, lo, pip=None):
    pip = pip or mt5c.pip_size(symbol)
    if not pip:
        return None, None
    hi = max(hi, entry)
    lo = min(lo, entry)
    if side == "buy":
        mfe, mae = hi - entry, entry - lo
    else:
        mfe, mae = entry - lo, hi - entry
    return round(mfe / pip, 1), round(mae / pip, 1)


def enrich_live(positions):
    """Add mfe_pips / mae_pips to each open-position dict (in place)."""
    now = time.time()
    live = set()
    for p in positions:
        tk = p["ticket"]
        live.add(tk)
        c = _live_cache.get(tk)
        if c is None or now > c["until"]:
            hi, lo = _extremes(p["symbol"], p["time"], now)
            if hi is None:
                hi, lo = p["price_open"], p["price_open"]
            c = {"until": now + LIVE_TTL, "hi": hi, "lo": lo,
                 "pip": mt5c.pip_size(p["symbol"])}
            _live_cache[tk] = c
        # blend the current price so the extreme tracks between candle fetches
        c["hi"] = max(c["hi"], p["price_current"], p["price_open"])
        c["lo"] = min(c["lo"], p["price_current"], p["price_open"])
        p["mfe_pips"], p["mae_pips"] = _pips(
            p["symbol"], p["side"], p["price_open"], c["hi"], c["lo"], c["pip"])
    for tk in list(_live_cache):
        if tk not in live:
            _live_cache.pop(tk, None)


def risk_pips(symbol, entry_price, position_id, comment=None):
    """Original risk in pips: |entry − initial SL| / pip, where the initial SL
    is the stop the position was OPENED with (see mt5_client._initial_sl). None
    if the trade had no stop at entry. The close-deal comment is deliberately
    NOT used — it often carries a trailed/breakeven stop, not the real risk."""
    if entry_price is None or not position_id:
        return None
    pip = mt5c.pip_size(symbol)
    if not pip:
        return None
    sl = mt5c.initial_sl(position_id)
    if not sl:
        return None
    rp = abs(entry_price - sl) / pip
    return round(rp, 1) if rp > 0 else None


RR_SANE_CAP = 20.0  # |R| beyond this ⇒ the stop was ~breakeven/trailed, not real risk


def rr_from_pips(mfe_pips, mae_pips, risk):
    """(max achieved R, max losing R) from pip excursions and risk-in-pips.
    max achieved R is positive; max losing R is negative. Returns (None, None)
    if the stop is so tight that R is implausible — that's a breakeven/trailed
    artifact, not the trade's original risk, and a huge R would only mislead."""
    if not risk or risk <= 0 or mfe_pips is None or mae_pips is None:
        return None, None
    mx, mn = mfe_pips / risk, -mae_pips / risk
    if mx > RR_SANE_CAP or mn < -RR_SANE_CAP:
        return None, None
    return round(mx, 2), round(mn, 2)


def for_closed(deal_ticket, symbol, side, entry_price, entry_time, exit_time,
               position_id=None, comment=None):
    """MFE/MAE (+ risk in pips) for a closed trade, cached in the DB."""
    cached = db.get_excursion(deal_ticket)
    if cached and cached.get("risk_pips") is not None:
        return cached
    hi, lo = _extremes(symbol, entry_time, exit_time)
    if hi is None:
        return cached  # keep any partial cache; try again later
    mfe, mae = _pips(symbol, side, entry_price, hi, lo)
    rp = (cached.get("risk_pips") if cached else None) \
        or risk_pips(symbol, entry_price, position_id, comment)
    res = {"mfe_pips": mfe, "mae_pips": mae, "risk_pips": rp}
    # store -1 sentinel for "checked, no stop" so we don't re-query every load
    db.save_excursion(deal_ticket, mfe, mae, rp if rp is not None else -1.0)
    return res


def net_pips(symbol, side, entry_price, close_price):
    """Pips the trade actually netted, entry → close, signed by direction."""
    if entry_price is None or close_price is None:
        return None
    pip = mt5c.pip_size(symbol)
    if not pip:
        return None
    move = (close_price - entry_price) if side == "buy" else (entry_price - close_price)
    return round(move / pip, 1)


def enrich_journal(days, fetch_budget=60, risk_ref_usd=0.0):
    """Add net pips + mfe_pips / mae_pips to every close in the journal (in place).

    net_pips is cheap (no candle fetch) so it's always filled. MFE/MAE cost one
    candle fetch each when uncached, capped at fetch_budget per request (the
    rest fill in on later visits; closed-trade results are cached forever).

    risk_ref_usd > 0 enables a SYNTHETIC R for stopless trades: their $ excursion
    ÷ this reference (the max-loss-per-trade budget). Flagged rr_synthetic=True."""
    for day in days:
        for c in day.get("closes", []):
            c["net_pips"] = net_pips(c["symbol"], c.get("side", "buy"),
                                     c.get("entry_price"), c.get("price"))
            c["max_rr"] = c["min_rr"] = None
            cached = db.get_excursion(c["ticket"])
            # fully cached (incl. risk) → use it, no fetch
            if cached and cached.get("risk_pips") is not None:
                c["mfe_pips"], c["mae_pips"] = cached["mfe_pips"], cached["mae_pips"]
                c["max_rr"], c["min_rr"] = rr_from_pips(
                    cached["mfe_pips"], cached["mae_pips"], cached["risk_pips"])
                continue
            # cached pips but risk missing (old row) → backfill risk cheaply, no candle fetch
            if cached and cached.get("mfe_pips") is not None:
                c["mfe_pips"], c["mae_pips"] = cached["mfe_pips"], cached["mae_pips"]
                rp = risk_pips(c["symbol"], c.get("entry_price"),
                               c.get("position_id"), c.get("comment"))
                db.save_excursion(c["ticket"], cached["mfe_pips"], cached["mae_pips"],
                                  rp if rp is not None else -1.0)
                c["max_rr"], c["min_rr"] = rr_from_pips(
                    cached["mfe_pips"], cached["mae_pips"], rp)
                continue
            if fetch_budget <= 0 or not c.get("entry_time") or not c.get("entry_price"):
                c["mfe_pips"] = c["mae_pips"] = None
                continue
            fetch_budget -= 1
            res = for_closed(c["ticket"], c["symbol"], c.get("side", "buy"),
                             c["entry_price"], c["entry_time"], c["time"],
                             c.get("position_id"), c.get("comment"))
            c["mfe_pips"] = res["mfe_pips"] if res else None
            c["mae_pips"] = res["mae_pips"] if res else None
            if res:
                c["max_rr"], c["min_rr"] = rr_from_pips(
                    res["mfe_pips"], res["mae_pips"], res.get("risk_pips"))

    # dollarize the excursions: worst drawdown (mae_usd, neg) and best unrealized
    # (mfe_usd, pos) in money — how much heat / how much was left on the table
    for day in days:
        for c in day.get("closes", []):
            c["rr_synthetic"] = False
            pv = mt5c.pip_dollar(c["symbol"])
            vol = c.get("volume") or 0
            if pv and c.get("mfe_pips") is not None and c.get("mae_pips") is not None:
                c["mfe_usd"] = round(c["mfe_pips"] * pv * vol, 2)
                c["mae_usd"] = -round(c["mae_pips"] * pv * vol, 2)
            else:
                c["mfe_usd"] = c["mae_usd"] = None
            # synthetic R for stopless trades: $ excursion vs the risk budget
            if c.get("max_rr") is None and risk_ref_usd > 0 \
                    and c["mfe_usd"] is not None:
                c["max_rr"] = round(c["mfe_usd"] / risk_ref_usd, 2)
                c["min_rr"] = round(c["mae_usd"] / risk_ref_usd, 2)
                c["rr_synthetic"] = True
