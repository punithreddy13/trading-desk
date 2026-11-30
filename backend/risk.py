"""Risk engine: pre-trade validation, overtrading warnings, trading-lock state.

Every check returns {rule, status, message} with status in
  pass | warn | block
The overall verdict is "blocked" if any check blocks, "danger" if a blocking
threshold is within 20%, "warning" if any warns, else "safe".
"""
import os
import re
import time
from datetime import date, datetime
from pathlib import Path

from . import database as db
from . import mt5_client as mt5c
from . import stats

ALLOW_LIVE = os.environ.get("ALLOW_LIVE_TRADING", "false").strip().lower() == "true"
_DESK_DIR = Path(__file__).resolve().parent.parent
_switch_at = None


def live_switch_location():
    """Where THIS desk's ALLOW_LIVE_TRADING is set, as (file path, line number or None).

    A second desk is started by its own start_*.bat, which sets the variable before Python
    runs, and load_dotenv never overrides it, so the .env line (shared by every desk) is not
    the one that counts there. Find the start file that sets this desk's DESK_PORT; the main
    desk (no DESK_PORT) reads .env. Read once: a change needs a desk restart anyway."""
    global _switch_at
    if _switch_at is not None:
        return _switch_at
    port = os.environ.get("DESK_PORT", "").strip()
    is_set = re.compile(r'^\s*set\s+"?ALLOW_LIVE_TRADING=', re.I)
    found = None
    if port:
        for bat in sorted(_DESK_DIR.glob("start*.bat")):
            try:
                lines = bat.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            if any(re.match(rf'^\s*set\s+"?DESK_PORT={re.escape(port)}\b', ln, re.I) for ln in lines):
                n = next((i for i, ln in enumerate(lines, 1) if is_set.match(ln)), None)
                found = (str(bat), n)
                break
    if found is None:
        env = _DESK_DIR / ".env"
        try:
            lines = env.read_text(encoding="utf-8", errors="replace").splitlines()
            n = next((i for i, ln in enumerate(lines, 1)
                      if re.match(r"^\s*ALLOW_LIVE_TRADING\s*=", ln)), None)
        except OSError:
            n = None
        found = (str(env), n)
    _switch_at = found
    return found


def live_guard(account):
    """Trade execution / auto-close only on demo unless explicitly enabled."""
    if account and not account["is_demo"] and not ALLOW_LIVE:
        path, line = live_switch_location()
        where = (f"line {line} of {path}" if line else path)
        to = ("set ALLOW_LIVE_TRADING=true" if path.lower().endswith(".bat")
              else "ALLOW_LIVE_TRADING=true")
        return ("This is a REAL account and ALLOW_LIVE_TRADING is not enabled. "
                "Trade execution and auto-close are disabled. To allow them, change "
                f"{where} to {to} and restart this desk, only if you accept the risk.")
    return None


def symbol_rule_for(symbol, rules):
    """Match per-symbol rule by prefix: 'XAUUSD' matches XAUUSDz / XAUUSDm."""
    sym = symbol.upper()
    for prefix, rule in (rules.get("symbol_rules") or {}).items():
        if sym.startswith(prefix.upper()):
            return prefix, rule
    return None, None


def estimate_risk(symbol, side, lots, sl):
    """Estimated $ loss if SL is hit, plus margin. Returns dict or error str."""
    info = mt5c.symbol_info(symbol)
    if info is None:
        return f"unknown symbol {symbol}"
    entry = info["ask"] if side == "buy" else info["bid"]
    if entry is None:
        return f"no live price for {symbol}"
    out = {"entry": entry, "margin": mt5c.calc_margin(symbol, side, lots, entry),
           "sl_risk": None, "sl_distance": None, "tick_value": info["tick_value"],
           "info": info}
    if sl and sl > 0:
        dist = (entry - sl) if side == "buy" else (sl - entry)
        if dist <= 0:
            return ("stop loss is on the wrong side of the price "
                    f"(entry ~{entry}, sl {sl}, {side})")
        out["sl_distance"] = dist

        # Ask the server what a stop-out costs. trade_tick_value is NOT
        # reliable — FundingPips-SIM1 reports XAUUSD as 0.01 when it is 1.00,
        # a 100x understatement of gold risk. order_calc_profit is the same
        # calculation the server runs when the stop fills.
        booked = mt5c.calc_profit(symbol, side, lots, entry, sl)
        if booked is not None and abs(booked) > 0:
            out["sl_risk"] = round(abs(booked), 2)
            out["risk_source"] = "server"
            return out

        if info["tick_size"] <= 0 or info["tick_value"] <= 0:
            # never let bad symbol specs read as "$0 risk"
            return (f"cannot estimate SL risk for {symbol}: broker reports no "
                    "tick size/value. Refusing to treat unknown risk as zero.")
        ticks = dist / info["tick_size"]
        out["sl_risk"] = round(ticks * info["tick_value"] * lots, 2)
        out["risk_source"] = "tick_formula"
    return out


def today_state(days, positions, settings):
    """Everything the rules need to know about today."""
    rules = settings["risk"]
    today = days.get(stats.server_today(), {"pnl": 0.0, "trades": 0, "entries": 0,
                                    "lots": 0.0, "closes": []})
    floating = sum(p["profit"] + p["swap"] for p in positions)
    realized = today.get("pnl", 0.0)
    daily_total = realized + floating
    goal = float(settings["goals"].get("daily") or 0)
    max_daily_loss = float(rules.get("max_daily_loss") or 0)
    last_loss_close = None
    for c in sorted(today.get("closes", []), key=lambda c: c["time"], reverse=True):
        if c["pnl"] < 0:
            last_loss_close = c
            break
    closes = today.get("closes", [])
    # gross damage from today's LOSING trades (realized), plus any floating loss
    realized_loss = sum(c["pnl"] for c in closes if c["pnl"] < 0)
    realized_win = sum(c["pnl"] for c in closes if c["pnl"] >= 0)
    floating_loss = min(floating, 0.0)
    return {
        "realized_today": round(realized, 2),
        "floating": round(floating, 2),
        "loss_today": round(realized_loss + floating_loss, 2),   # total loss (neg)
        "realized_loss_today": round(realized_loss, 2),
        "win_today": round(realized_win, 2),
        "max_daily_loss": max_daily_loss,
        "daily_total": round(daily_total, 2),
        "trades_today": today.get("trades", 0),
        "entries_today": today.get("entries", 0),
        "lots_today": today.get("lots", 0.0),
        "open_trades": len(positions),
        "open_lots": round(sum(p["volume"] for p in positions), 2),
        "goal_reached": goal > 0 and daily_total >= goal,
        "loss_limit_hit": max_daily_loss > 0 and daily_total <= -max_daily_loss,
        "last_loss_close": last_loss_close,
    }


def trading_locked(state, settings):
    """Hard locks that apply before any per-trade check."""
    reasons = []
    rules = settings["risk"]
    if state["loss_limit_hit"] and rules.get("block_after_daily_loss", True):
        reasons.append(
            f"Daily loss limit hit ({state['daily_total']:+.2f} vs "
            f"-{rules['max_daily_loss']:.2f}). No new trades today.")
    if state["goal_reached"] and settings.get("lock_on_goal"):
        reasons.append(
            f"Daily goal reached ({state['daily_total']:+.2f}). "
            "Lock mode is on — stop trading for today.")
    return reasons


def validate_trade(symbol, side, lots, sl, tp, account, positions, days, settings):
    """Full pre-trade rule evaluation. Returns dict with verdict + checks + estimate."""
    rules = settings["risk"]
    checks = []
    state = today_state(days, positions, settings)

    def add(rule, status, message):
        checks.append({"rule": rule, "status": status, "message": message})

    guard = live_guard(account)
    if guard:
        add("live_account_guard", "block", guard)

    est = estimate_risk(symbol, side, lots, sl)
    if isinstance(est, str):
        add("price_data", "block", est)
        est = None

    for reason in trading_locked(state, settings):
        add("daily_lock", "block", reason)

    balance = account["balance"] if account else 0.0

    # --- stop loss required ---
    if not sl or sl <= 0:
        if rules.get("require_stop_loss", True):
            add("stop_loss_required", "block",
                "No stop loss set. A stop is required (you can disable this in "
                "risk settings, but you shouldn't).")
        else:
            add("stop_loss_required", "warn",
                "No stop loss. Risk on this trade is UNLIMITED until you set one.")

    # --- max loss per trade ---
    max_per_trade = float(rules.get("max_loss_per_trade") or 0)
    if est and est["sl_risk"] is not None and max_per_trade > 0:
        if est["sl_risk"] > max_per_trade:
            add("max_loss_per_trade", "block",
                f"Estimated SL risk ${est['sl_risk']:.2f} exceeds your "
                f"${max_per_trade:.2f} max loss per trade. Reduce lots or tighten SL.")
        elif est["sl_risk"] > 0.8 * max_per_trade:
            add("max_loss_per_trade", "warn",
                f"Estimated SL risk ${est['sl_risk']:.2f} is close to your "
                f"${max_per_trade:.2f} per-trade cap.")
        else:
            add("max_loss_per_trade", "pass",
                f"Estimated SL risk ${est['sl_risk']:.2f} within "
                f"${max_per_trade:.2f} cap.")

    # --- absolute lot cap ---
    max_lot = float(rules.get("max_lot_size") or 0)
    if max_lot > 0 and lots > max_lot:
        add("max_lot_size", "block",
            f"{lots} lots exceeds your max lot size {max_lot}.")

    # --- broker volume constraints (min / max / step) ---
    if est:
        info = est["info"]
        vmin, vmax, vstep = info["volume_min"], info["volume_max"], info["volume_step"]
        if lots < vmin:
            add("volume_limits", "block",
                f"{lots} lots is below the broker minimum {vmin} for {symbol}.")
        elif vmax and lots > vmax:
            add("volume_limits", "block",
                f"{lots} lots exceeds the broker maximum {vmax} for {symbol}.")
        elif vstep and abs(round(lots / vstep) * vstep - lots) > 1e-8:
            add("volume_limits", "block",
                f"{lots} lots is not a multiple of the {vstep} lot step for "
                f"{symbol} (try {round(round(lots / vstep) * vstep, 4)}).")

    # --- per-symbol dynamic cap (the XAUUSD-on-a-$100-account rule) ---
    prefix, srule = symbol_rule_for(symbol, rules)
    if srule and balance > 0:
        per100 = float(srule.get("max_lot_per_100_balance") or 0)
        if per100 > 0:
            allowed = round(balance / 100.0 * per100, 4)
            label = srule.get("label", prefix)
            if lots > allowed * 3:
                add("symbol_lot_cap", "block",
                    f"DANGER: {lots} lots of {label} on a ${balance:.2f} account. "
                    f"Safe cap is {allowed:.2f} lots ({per100}/100$ of balance) — "
                    f"this is {lots / allowed:.0f}x over it. Blocked.")
            elif lots > allowed:
                add("symbol_lot_cap", "warn",
                    f"{lots} lots of {label} exceeds the {allowed:.2f}-lot safe cap "
                    f"for a ${balance:.2f} account. High risk of margin wipeout.")
            else:
                add("symbol_lot_cap", "pass",
                    f"{label} lot size within the {allowed:.2f}-lot cap for your balance.")

    # --- trades per day (count entries too, so holding trades open can't dodge it) ---
    max_trades = int(rules.get("max_trades_per_day") or 0)
    trades_used = max(state["trades_today"], state["entries_today"])
    if max_trades > 0:
        if trades_used >= max_trades:
            add("max_trades_per_day", "block",
                f"Already {trades_used} trades today (max {max_trades}). "
                "Overtrading — stop for the day.")
        elif trades_used >= 0.8 * max_trades:
            add("max_trades_per_day", "warn",
                f"{trades_used} of {max_trades} daily trades used.")

    # --- lots per day (closed volume + currently open volume) ---
    max_lots_day = float(rules.get("max_lots_per_day") or 0)
    lots_used = state["lots_today"] + state["open_lots"]
    if max_lots_day > 0 and lots_used + lots > max_lots_day:
        add("max_lots_per_day", "block",
            f"This trade would take today's volume to "
            f"{lots_used + lots:.2f} lots (max {max_lots_day}, "
            f"{state['lots_today']:.2f} closed + {state['open_lots']:.2f} open).")

    # --- open trades at once ---
    max_open = int(rules.get("max_open_trades") or 0)
    if max_open > 0 and state["open_trades"] >= max_open:
        add("max_open_trades", "block",
            f"{state['open_trades']} positions already open (max {max_open}).")

    # --- margin sanity ---
    if est and est["margin"] is not None and account:
        if est["margin"] > account["free_margin"]:
            add("margin", "block",
                f"Required margin ${est['margin']:.2f} exceeds free margin "
                f"${account['free_margin']:.2f}.")
        elif est["margin"] > 0.5 * max(account["free_margin"], 0.01):
            add("margin", "warn",
                f"This trade uses ${est['margin']:.2f} of your "
                f"${account['free_margin']:.2f} free margin (>50%).")

    # --- goal reached (soft warn unless lock mode) ---
    if state["goal_reached"] and not settings.get("lock_on_goal") \
            and rules.get("warn_after_goal", True):
        add("goal_reached", "warn",
            f"Daily goal already reached ({state['daily_total']:+.2f}). "
            "Goal completed — stop trading recommended.")

    # --- revenge trading ---
    cooldown = float(rules.get("revenge_cooldown_min") or 0)
    llc = state["last_loss_close"]
    if cooldown > 0 and llc:
        mins_since = (time.time() - llc["time"]) / 60.0
        if mins_since < cooldown:
            add("revenge_trade", "warn",
                f"You closed a loss ({llc['pnl']:+.2f} on {llc['symbol']}) only "
                f"{mins_since:.0f} min ago. Possible revenge trade — wait "
                f"{cooldown - mins_since:.0f} more min.")

    # --- lot escalation ---
    factor = float(rules.get("lot_escalation_factor") or 0)
    closes = days.get(stats.server_today(), {}).get("closes", [])
    if factor > 0 and len(closes) >= 2:
        avg_lot = sum(c["volume"] for c in closes) / len(closes)
        if avg_lot > 0 and lots > factor * avg_lot:
            add("lot_escalation", "warn",
                f"Lot size {lots} is {lots / avg_lot:.1f}x your average today "
                f"({avg_lot:.2f}). Aggressive sizing after wins/losses is how "
                "accounts blow up.")

    blocked = [c for c in checks if c["status"] == "block"]
    warned = [c for c in checks if c["status"] == "warn"]
    if blocked:
        verdict = "blocked"
    elif est and est["sl_risk"] is not None and max_per_trade > 0 \
            and est["sl_risk"] > 0.8 * max_per_trade:
        verdict = "danger"
    elif warned:
        verdict = "warning"
    else:
        verdict = "safe"

    return {
        "verdict": verdict,
        "checks": checks,
        "estimate": {
            "entry": est["entry"] if est else None,
            "sl_risk": est["sl_risk"] if est else None,
            "margin": est["margin"] if est else None,
        },
        "state": state,
    }


RAPID_WINDOW_MIN = 15      # how far back "trading too fast" looks
RAPID_CAUTION = 3          # entries inside the window that raise a caution
RAPID_DANGER = 5           # entries inside the window that raise a danger alarm


def live_warnings(state, settings, positions, recent_entries=0):
    """Banner warnings computed every monitor tick (not tied to a new order)."""
    warnings = []
    if recent_entries >= RAPID_DANGER:
        warnings.append({
            "level": "danger", "code": "rapid_fire",
            "message": (f"OVERTRADING: {recent_entries} new trades in the last "
                        f"{RAPID_WINDOW_MIN} min. Stop and step away.")})
    elif recent_entries >= RAPID_CAUTION:
        warnings.append({
            "level": "warning", "code": "rapid_fire_caution",
            "message": (f"Caution: {recent_entries} new trades in the last "
                        f"{RAPID_WINDOW_MIN} min. Slow down.")})
    rules = settings["risk"]
    goal = float(settings["goals"].get("daily") or 0)

    if state["loss_limit_hit"]:
        warnings.append({
            "level": "danger", "code": "daily_loss",
            "message": (f"DAILY LOSS LIMIT HIT: {state['daily_total']:+.2f} "
                        f"(limit -{rules['max_daily_loss']:.2f}). "
                        "New trades are blocked for today.")})
    elif rules.get("max_daily_loss", 0) > 0 and \
            state["daily_total"] <= -0.7 * float(rules["max_daily_loss"]):
        warnings.append({
            "level": "warning", "code": "near_daily_loss",
            "message": (f"Approaching daily loss limit: {state['daily_total']:+.2f} "
                        f"of -{rules['max_daily_loss']:.2f}.")})

    if state["goal_reached"] and goal > 0:
        warnings.append({
            "level": "success", "code": "goal_reached",
            "message": (f"Goal completed ({state['daily_total']:+.2f} ≥ "
                        f"{goal:.2f}). Stop trading recommended."
                        + (" Lock mode active — new trades blocked."
                           if settings.get("lock_on_goal") else ""))})

    max_trades = int(rules.get("max_trades_per_day") or 0)
    if max_trades > 0 and state["trades_today"] >= max_trades:
        warnings.append({
            "level": "danger", "code": "overtrading",
            "message": (f"Overtrading: {state['trades_today']} trades today "
                        f"(max {max_trades}). Step away.")})
    elif max_trades > 0 and state["trades_today"] >= 0.8 * max_trades:
        warnings.append({
            "level": "warning", "code": "near_overtrading",
            "message": f"{state['trades_today']}/{max_trades} daily trades used."})

    max_per_trade = float(rules.get("max_loss_per_trade") or 0)
    if max_per_trade > 0:
        for p in positions:
            pl = p["profit"] + p["swap"]
            if pl <= -0.8 * max_per_trade:
                warnings.append({
                    "level": "danger", "code": "position_risk",
                    "message": (f"{p['symbol']} #{p['ticket']} floating "
                                f"{pl:+.2f} — at/near your ${max_per_trade:.2f} "
                                "per-trade max loss.")})
    return warnings
