"""Automated trade management: take profit, break-even, trail, cash-out.

Everything here is measured in R — one R is the distance from entry to the
INITIAL stop, in money. A "1:2" target means +2R. Working in R rather than
price is what lets one setting behave the same on a 0.01-lot gold trade and a
2-lot EURUSD one.

Rules, evaluated in this order each tick (first match per category wins):

  1. cash_out    close everything at a floating $ figure ($200/$500/$1000)
  2. targets     partial or full close at an R multiple (1:1, 1:2, 1:3 ...)
  3. break_even  move the stop to entry (+offset) once price reaches N R
  4. trail       ratchet the stop behind price, never loosening it:
                   - candle: behind the last CLOSED candle's low/high (c2c)
                   - r_step: keep the stop N R behind the best price seen
                   - atr:    N x ATR behind the best price seen

Order matters. Cash-out runs first because it is the one the user reaches for
when they want the money off the table regardless of structure. Break-even runs
before trail so a trail can never be the thing that first removes risk.

WHAT THE BACKTESTS IN THIS REPO ACTUALLY SAY — read before switching this on:

  * vp-algo (Gold, A+ Trapped Trader): BE at 0.5R + 50% off at 1R + 3R runner
    gives PF 2.00. EVERY trailing variant tested landed 1.67-1.88. Trailing was
    measured and rejected there.
  * xau-scalper (Gold 1m, 2023-2026): scale-out was net-NEGATIVE. Only the
    pyramid family came out positive.

Two of this repo's own studies say partial exits and trails are not free. They
cut the right tail more than they cut the left. Treat every option below as
something to test on your own trades, not as an upgrade.
"""
import time

from . import database as db
from . import mt5_client as mt5c

# per-ticket working state: best price seen, what has already fired
_state = {}


def _pos_state(ticket):
    return _state.setdefault(ticket, {
        "best": None,          # best price reached (high-water for the side)
        "fired": set(),        # target labels already executed
        "be_done": False,
        "opened_at": time.time(),
        "initial_sl": None,
        "risk_money": None,
    })


def forget(open_tickets):
    """Drop state for positions that no longer exist."""
    for t in list(_state):
        if t not in open_tickets:
            _state.pop(t, None)


def reset():
    _state.clear()


# ---------------------------------------------------------------- R maths

def risk_money(p, initial_sl):
    """$ risk of this position from entry to its INITIAL stop, or None.

    Uses order_calc_profit, never trade_tick_value — that field is 100x wrong
    for XAUUSD on FundingPips-SIM1, which would make every R multiple here
    100x too small and fire targets almost immediately.
    """
    if not initial_sl:
        return None
    v = mt5c.calc_profit(p["symbol"], p["side"], p["volume"],
                         p["price_open"], initial_sl)
    if v is None:
        return None
    return abs(v)


def current_r(p, risk):
    """Where the trade is now, in R (floating profit / initial risk)."""
    if not risk or risk <= 0:
        return None
    return (p["profit"] + p["swap"]) / risk


def price_at_r(p, initial_sl, r):
    """The price that corresponds to +r R for this position."""
    dist = abs(p["price_open"] - initial_sl)
    if p["side"] == "buy":
        return p["price_open"] + dist * r
    return p["price_open"] - dist * r


# ---------------------------------------------------------------- helpers

def _better(side, a, b):
    """The more favourable of two prices for this side."""
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b) if side == "buy" else min(a, b)


def _is_improvement(side, new_sl, old_sl):
    """A stop may only ever move toward profit. Never widen risk."""
    if not new_sl:
        return False
    if not old_sl:
        return True
    return new_sl > old_sl if side == "buy" else new_sl < old_sl


def _atr(symbol, timeframe, period):
    bars = mt5c.rates(symbol, timeframe, period + 2)
    if not bars or len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def _last_closed_candle(symbol, timeframe):
    """The most recent CLOSED bar. rates() returns the forming bar last, so
    index -2 is the one that has actually completed — trailing off the live
    bar would move the stop on every tick and stop you out on noise."""
    bars = mt5c.rates(symbol, timeframe, 4)
    if not bars or len(bars) < 2:
        return None
    return bars[-2]


# ---------------------------------------------------------------- the engine

def plan(p, cfg, initial_sl):
    """Decide what (if anything) to do with one position.

    Pure: returns a list of actions, performs none of them. That keeps the
    decision testable without a broker attached.
    Each action: {kind: close|partial|sl, ...reason}
    """
    actions = []
    st = _pos_state(p["ticket"])
    pl = p["profit"] + p["swap"]

    # high-water mark, for trails
    px = p["price_current"]
    st["best"] = _better(p["side"], st["best"], px)

    risk = st.get("risk_money")
    if risk is None:
        risk = risk_money(p, initial_sl)
        st["risk_money"] = risk
    r_now = current_r(p, risk)

    # ---- 1. cash-out ladder: pure money, no structure ----
    co = cfg.get("cash_out") or {}
    if co.get("enabled"):
        level = float(co.get("amount") or 0)
        if level > 0 and pl >= level:
            actions.append({
                "kind": "close", "rule": "cash_out",
                "reason": (f"floating {pl:+.2f} reached the "
                           f"${level:,.0f} cash-out level")})
            return actions          # closing in full — nothing else matters

    # ---- 2. R targets (partial or full) ----
    if r_now is not None:
        for t in sorted(cfg.get("targets") or [], key=lambda x: float(x.get("r") or 0)):
            if not t.get("enabled"):
                continue
            label = t.get("label") or f"{t.get('r')}R"
            if label in st["fired"]:
                continue
            r_target = float(t.get("r") or 0)
            if r_target <= 0 or r_now < r_target:
                continue
            pct = float(t.get("close_pct") or 100)
            if pct >= 100:
                actions.append({
                    "kind": "close", "rule": f"target_{label}", "label": label,
                    "reason": (f"hit {r_now:.2f}R (target {r_target:g}R = "
                               f"1:{r_target:g}), closing in full")})
                return actions
            lots = round(p["volume"] * pct / 100.0, 8)
            actions.append({
                "kind": "partial", "lots": lots, "rule": f"target_{label}",
                "label": label,
                "reason": (f"hit {r_now:.2f}R (target {r_target:g}R), "
                           f"booking {pct:g}% ({lots} lots)")})

    # ---- 3. break-even ----
    be = cfg.get("break_even") or {}
    if be.get("enabled") and not st["be_done"] and r_now is not None and initial_sl:
        trigger = float(be.get("trigger_r") or 1.0)
        if r_now >= trigger:
            # offset in R, so it scales with the trade's own risk
            off_r = float(be.get("offset_r") or 0.0)
            new_sl = price_at_r(p, initial_sl, off_r)
            if _is_improvement(p["side"], new_sl, p["sl"]):
                actions.append({
                    "kind": "sl", "price": new_sl, "rule": "break_even",
                    "mark_be": True,
                    "reason": (f"reached {r_now:.2f}R (trigger {trigger:g}R) — "
                               f"stop to break-even"
                               + (f" +{off_r:g}R" if off_r else ""))})

    # ---- 4. trailing ----
    tr = cfg.get("trail") or {}
    if tr.get("enabled"):
        mode = tr.get("mode") or "candle"
        start_r = float(tr.get("start_r") or 0)
        if r_now is None or r_now >= start_r:
            new_sl = None
            why = ""
            if mode == "candle":
                bar = _last_closed_candle(p["symbol"], tr.get("timeframe") or "M15")
                if bar:
                    buf = float(tr.get("buffer_points") or 0) * _point(p["symbol"])
                    new_sl = (bar["low"] - buf) if p["side"] == "buy" \
                        else (bar["high"] + buf)
                    why = (f"behind the last closed {tr.get('timeframe') or 'M15'} "
                           f"candle ({'low' if p['side'] == 'buy' else 'high'} "
                           f"{bar['low'] if p['side'] == 'buy' else bar['high']})")
            elif mode == "r_step" and initial_sl:
                dist = abs(p["price_open"] - initial_sl) * float(tr.get("distance_r") or 1.0)
                new_sl = (st["best"] - dist) if p["side"] == "buy" else (st["best"] + dist)
                why = f"{tr.get('distance_r')}R behind the best price {st['best']}"
            elif mode == "r_ladder" and initial_sl:
                # Stepped, not continuous: the stop only moves when the trade
                # crosses a whole-R milestone, and locks in one rung below it.
                #   best +1R -> stop at entry (break-even)
                #   best +2R -> stop at +1R
                #   best +3R -> stop at +2R ... and so on.
                # Between milestones the stop stays put, which is the point --
                # a continuous 1R trail at +2.5R sits at +1.5R and gets clipped
                # by ordinary noise; the ladder waits for the full step.
                one_r = abs(p["price_open"] - initial_sl)
                step = float(tr.get("step_r") or 1.0)
                lag = float(tr.get("lag_r") or 1.0)
                best_r = ((st["best"] - p["price_open"]) if p["side"] == "buy"
                          else (p["price_open"] - st["best"])) / one_r if one_r else 0.0
                rung = int(best_r // step) * step          # highest milestone reached
                lock_r = rung - lag                        # what that milestone locks in
                if lock_r >= 0:
                    new_sl = price_at_r(p, initial_sl, lock_r)
                    why = (f"ladder: best {best_r:.2f}R crossed the {rung:g}R rung, "
                           f"stop locks in {lock_r:g}R")
            elif mode == "atr":
                a = _atr(p["symbol"], tr.get("timeframe") or "M15",
                         int(tr.get("atr_period") or 14))
                if a:
                    dist = a * float(tr.get("atr_mult") or 2.0)
                    new_sl = (st["best"] - dist) if p["side"] == "buy" \
                        else (st["best"] + dist)
                    why = (f"{tr.get('atr_mult')}x ATR({tr.get('atr_period')}) "
                           f"= {dist:.5f} behind {st['best']}")
            if _is_improvement(p["side"], new_sl, p["sl"]):
                actions.append({"kind": "sl", "price": new_sl, "rule": f"trail_{mode}",
                                "reason": f"trailing stop {why}"})

    return actions


def _point(symbol):
    info = mt5c.symbol_info(symbol)
    return info["point"] if info else 0.0


# ---------------------------------------------------------------- execution

def apply(positions, settings, in_scope, dry_run=False):
    """Run the manager over every in-scope position. Returns a report list."""
    cfg = settings.get("manage") or {}
    if not cfg.get("enabled"):
        return []
    forget({p["ticket"] for p in positions})
    out = []
    for p in positions:
        if not in_scope(p):
            continue
        st = _pos_state(p["ticket"])
        if st["initial_sl"] is None:
            st["initial_sl"] = mt5c.initial_sl(p["ticket"]) or p["sl"] or 0.0
        initial_sl = st["initial_sl"]

        # a position with no stop, ever, has no R — money rules still work
        for act in plan(p, cfg, initial_sl):
            rec = {"ticket": p["ticket"], "symbol": p["symbol"],
                   "rule": act["rule"], "reason": act["reason"],
                   "kind": act["kind"], "dry_run": dry_run}
            if dry_run:
                out.append({**rec, "ok": None, "message": "simulated"})
                continue

            if act["kind"] == "close":
                ok, msg, _ = mt5c.close_position(p["ticket"], comment="auto-manage close")
            elif act["kind"] == "partial":
                ok, msg, _ = mt5c.close_partial(p["ticket"], act["lots"])
            else:
                ok, msg, _ = mt5c.modify_sltp(p["ticket"], sl=act["price"])

            if ok:
                if act.get("label"):
                    st["fired"].add(act["label"])
                if act.get("mark_be"):
                    st["be_done"] = True
            out.append({**rec, "ok": ok, "message": msg})
            db.log_event(
                "auto_manage" if ok else "auto_manage_failed",
                f"{'AUTO-MANAGED' if ok else 'AUTO-MANAGE FAILED'} "
                f"{p['symbol']} #{p['ticket']}: {act['reason']}. {msg}",
                severity="info" if ok else "warning", symbol=p["symbol"],
                details={"ticket": p["ticket"], "action": act, "result": msg})
            if act["kind"] == "close" and ok:
                break        # position is gone; stop evaluating it
    return out


def preview(positions, settings, in_scope):
    """What WOULD fire right now, without touching anything."""
    cfg = settings.get("manage") or {}
    out = []
    for p in positions:
        if not in_scope(p):
            continue
        st = _pos_state(p["ticket"])
        initial_sl = st.get("initial_sl") or mt5c.initial_sl(p["ticket"]) or p["sl"] or 0.0
        risk = risk_money(p, initial_sl)
        out.append({
            "ticket": p["ticket"], "symbol": p["symbol"], "side": p["side"],
            "volume": p["volume"], "pnl": round(p["profit"] + p["swap"], 2),
            "initial_sl": initial_sl,
            "risk_money": round(risk, 2) if risk else None,
            "r_now": round(current_r(p, risk), 2) if risk else None,
            "fired": sorted(st["fired"]),
            "be_done": st["be_done"],
            "pending": [{"rule": a["rule"], "reason": a["reason"], "kind": a["kind"]}
                        for a in plan(p, cfg, initial_sl)],
        })
    return out
