"""Background monitor: polls MT5, evaluates risk state, auto-closes, broadcasts.

Runs in a plain thread (MT5 calls are blocking). It keeps `latest` — the full
overview payload — which both the REST layer and the WebSocket pushers read.

It also watches for positions opened OUTSIDE the dashboard (straight from the
MT5 terminal): revenge entries, trades after the daily loss limit, or after
the goal is reached, are detected and logged as violations either way.
"""
import threading
import time
import traceback
from datetime import date, datetime

from . import calc
from . import database as db
from . import excursion
from . import ffnews
from . import intermarket
from . import killswitch as ks
from . import manager
from . import mt5_client as mt5c
from . import risk as riskmod
from . import stats

DEALS_TTL = 10.0        # s between full history refetches
SNAPSHOT_EVERY = 10.0   # s between equity snapshots
WARN_DEDUP_SEC = 1800   # don't re-log the same warning event within 30 min


_CANDLE_SYMBOL = None
_CANDLE_REF = None


def _candle_clock(timeframe="H4"):
    """Time to the next H4 close, for the topbar. Never fatal.

    Gold is the reference, but it sleeps for an hour every day (the 5pm-New-York
    break) and its last tick freezes. The countdown then freezes and the broker
    offset reads one hour short (UTC+1 instead of UTC+2). So the 24/7 BTC feed is
    consulted too, and wins whenever gold disagrees with it or is stale.
    H4 bars sit on the same server-time grid for both."""
    global _CANDLE_SYMBOL, _CANDLE_REF
    try:
        from . import market
        if _CANDLE_SYMBOL is None:
            _CANDLE_SYMBOL = market.resolve_symbol("XAUUSD") or "XAUUSD"
        if _CANDLE_REF is None:
            _CANDLE_REF = market.resolve_symbol("BTCUSD") or "BTCUSD"
        gold = mt5c.candle_clock(_CANDLE_SYMBOL, timeframe)
        ref = mt5c.candle_clock(_CANDLE_REF, timeframe) if _CANDLE_REF != _CANDLE_SYMBOL else None
        if ref and not ref.get("stale"):
            if (not gold or gold.get("stale")
                    or gold.get("server_offset_h") != ref.get("server_offset_h")):
                return ref
        return gold or ref
    except Exception:
        return None


class Monitor:
    def __init__(self, poll_seconds=1.5):
        self.poll_seconds = poll_seconds
        self.latest = {"connected": False, "error": "starting up"}
        self._deals = []
        self._deals_at = 0.0
        self._last_snapshot = 0.0
        self._prev_tickets = set()
        self._known_deal_tickets = set()
        self._pos_sig = None
        self._entry_seen = None      # tickets seen last tick (None until the first tick)
        self._entry_times = []       # wall-clock times of recent new entries
        # max-trades enforcement: tickets open at the moment the cap was hit are
        # grandfathered (left alone); anything opened after gets auto-closed.
        self._maxtrade_grandfathered = None
        # same idea for the daily-loss hard stop
        self._dailyloss_grandfathered = None
        # positions open when the kill switch armed are grandfathered too
        self._ks_grandfathered = None
        self._ks_flattened = False
        self._stop = threading.Event()
        self._thread = None

    # ---------- lifecycle ----------
    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="risk-monitor")
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)  # let an in-flight auto-close finish + audit

    def invalidate_deals(self):
        """Force a history refetch on the next tick (call after any trade action)."""
        self._deals_at = 0.0

    def get_deals(self):
        """Cached deal history for REST handlers (refetches if stale)."""
        return self._refresh_deals()

    # ---------- helpers ----------
    def _refresh_deals(self, force=False):
        now = time.time()
        if force or now - self._deals_at > DEALS_TTL:
            fresh = stats.fetch_deals()
            # None = transient MT5 failure: keep the old cache. Never let a
            # blip zero out realized P&L (that would lift the daily-loss lock).
            if fresh is not None:
                self._deals = fresh
                self._deals_at = now
        return self._deals

    def _autoclose_scope(self, p, ac):
        if p["magic"] in set(ac.get("ignore_magics") or []):
            return False
        if ac.get("manual_only", True) and p["magic"] not in (0, db.DASHBOARD_MAGIC):
            return False
        return True

    def _log_warn_once(self, code, message, severity="warning", symbol=None, details=None):
        if not db.recent_event_exists(code, WARN_DEDUP_SEC, symbol=symbol):
            db.log_event(code, message, severity=severity, symbol=symbol,
                         details=details)

    # ---------- automated trade management ----------
    def _auto_manage(self, positions, settings, account, killstate):
        """Take-profit / break-even / trail / cash-out, per backend/manager.py.

        Forced to dry-run on a real account without the ALLOW_LIVE_TRADING
        opt-in: the same guard that stops the dashboard placing orders should
        stop it silently moving stops on a funded account.
        """
        cfg = settings.get("manage") or {}
        if not cfg.get("enabled"):
            return []
        dry = bool(cfg.get("dry_run"))
        guard = riskmod.live_guard(account)
        if guard and not dry:
            dry = True
            self._log_warn_once(
                "auto_manage_guarded",
                "Auto-manage is ON but this is a REAL account without "
                "ALLOW_LIVE_TRADING — running in dry-run. Nothing will be "
                "closed or moved.", severity="warning")
        if killstate["active"] and killstate["flatten_on_arm"]:
            return []   # the kill switch is flattening; don't fight it
        ac = settings["autoclose"]
        try:
            return manager.apply(positions, settings,
                                 lambda p: self._autoclose_scope(p, ac),
                                 dry_run=dry)
        except Exception:
            self._log_warn_once(
                "auto_manage_error",
                f"Auto-manage tick failed: {traceback.format_exc(limit=2)}",
                severity="warning")
            return []

    # ---------- kill-switch enforcement ----------
    def _enforce_killswitch(self, positions, settings, account, killstate):
        """While the lockout is active, close anything opened after it started.

        Positions already open when it armed are grandfathered unless the user
        chose flatten-on-arm — a lockout should stop new risk, not force you out
        of a hedged position at a random price.
        """
        if not killstate["active"]:
            self._ks_grandfathered = None
            self._ks_flattened = False
            return False
        if riskmod.live_guard(account):
            return False   # never auto-trade a real account without the opt-in

        ac = settings["autoclose"]
        if self._ks_grandfathered is None:
            if killstate["flatten_on_arm"] and not self._ks_flattened:
                self._ks_grandfathered = set()
                self._ks_flattened = True
                db.log_event("killswitch_flatten",
                             "Kill switch armed with flatten-on-arm: closing all "
                             "managed positions now.", severity="danger")
            else:
                self._ks_grandfathered = {p["ticket"] for p in positions}

        if not killstate["close_new"] and not killstate["flatten_on_arm"]:
            return True   # advisory lockout only

        for p in positions:
            if p["ticket"] in self._ks_grandfathered:
                continue
            if not self._autoclose_scope(p, ac):
                continue
            ok, msg, details = mt5c.close_position(p["ticket"], comment="killswitch close")
            if ok:
                db.log_event(
                    "auto_close_killswitch",
                    f"AUTO-CLOSED {p['symbol']} #{p['ticket']} ({p['side']} "
                    f"{p['volume']} lots): opened while the kill switch was "
                    "active. You are locked out — step away.",
                    severity="danger", symbol=p["symbol"],
                    details={"ticket": p["ticket"], "result": details})
                self.invalidate_deals()
            else:
                self._log_warn_once(
                    "auto_close_killswitch_fail",
                    f"Could not auto-close {p['symbol']} #{p['ticket']} "
                    f"(kill switch active): {msg}",
                    severity="warning", symbol=p["symbol"])
        return True

    def _enforce_profit_target(self, positions, settings, account):
        """Close everything once equity / floating P&L reaches the target.

        One-shot: it disarms itself after the last position is closed. If a
        close fails it stays armed and retries on the next tick.
        """
        pt = settings.get("profit_target") or {}
        if not pt.get("enabled") or not positions:
            return
        target = float(pt.get("value") or 0)
        if target <= 0 or riskmod.live_guard(account):
            return
        mode = pt.get("mode", "equity")
        cur = float(account["equity"] if mode == "equity" else account["floating_pnl"])
        if cur < target:
            return
        label = "equity" if mode == "equity" else "floating P&L"
        db.log_event("profit_target_hit",
                     f"PROFIT TARGET HIT: {label} ${cur:,.2f} >= ${target:,.2f}. "
                     f"Closing all {len(positions)} position(s).",
                     severity="info", details={"mode": mode, "target": target,
                                               "current": cur})
        failed = 0
        for p in positions:
            ok, msg, details = mt5c.close_position(p["ticket"], comment="profit-target close")
            if ok:
                db.log_event("profit_target_close",
                             f"Closed {p['symbol']} #{p['ticket']} ({p['side']} "
                             f"{p['volume']} lots) at the profit target.",
                             symbol=p["symbol"], details={"result": details})
            else:
                failed += 1
                self._log_warn_once(
                    "profit_target_close_fail",
                    f"Profit target: could not close {p['symbol']} #{p['ticket']}: "
                    f"{msg}. Will retry.", severity="warning", symbol=p["symbol"])
        self.invalidate_deals()
        if not failed:
            db.save_settings({"profit_target": {"enabled": False,
                                                "fired_at": time.time()}})

    # ---------- main loop ----------
    def _run(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                self.latest = {"connected": False,
                               "error": traceback.format_exc(limit=3)}
            self._stop.wait(self.poll_seconds)

    def _tick(self):
        settings = db.get_settings()
        account = mt5c.account()
        if account is None:
            self.latest = {"connected": False,
                           "error": mt5c.last_error() or "MT5 not connected"}
            return

        positions = mt5c.positions()
        if positions is None:
            return  # transient failure — keep last known state, retry next tick
        try:
            excursion.enrich_live(positions)  # adds mfe_pips / mae_pips
        except Exception:
            pass  # excursion is a nice-to-have; never break the risk tick

        # a change in the open-position set means something opened or closed:
        # refresh history NOW so realized P&L (and the revenge-trade window)
        # includes the close before any rule is evaluated.
        sig = frozenset(p["ticket"] for p in positions)
        force = sig != self._pos_sig
        self._pos_sig = sig
        deals = self._refresh_deals(force=force)
        days = stats.daily_buckets(deals)
        state = riskmod.today_state(days, positions, settings)
        # entries inside the rapid-trading window: tickets first seen by this loop
        now_t = time.time()
        if self._entry_seen is None:            # first tick only sets the baseline
            self._entry_seen = set(sig)
        else:
            for tk in sig - self._entry_seen:
                self._entry_times.append(now_t)
            self._entry_seen = set(sig)
        horizon = now_t - riskmod.RAPID_WINDOW_MIN * 60
        self._entry_times = [x for x in self._entry_times if x >= horizon]
        warnings = riskmod.live_warnings(state, settings, positions,
                                         recent_entries=len(self._entry_times))
        try:
            im = intermarket.snapshot(settings)
            warnings = list(warnings) + im["alerts"]
            try:                           # major Iran headlines from the Hot News wire
                from . import geoalerts
                warnings = list(warnings) + geoalerts.iran_alerts()
            except Exception:  # noqa: BLE001 -- never let the news wire break the monitor
                pass
        except Exception:
            im = {"enabled": False, "rows": {}, "pairs": {}, "alerts": []}
        lock_reasons = riskmod.trading_locked(state, settings)
        guard = riskmod.live_guard(account)
        deposit = stats.deposit_baseline(deals, account["balance"], settings)


        news = ffnews.feed.snapshot(
            int(settings["news"].get("blackout_before_min") or 15),
            int(settings["news"].get("blackout_after_min") or 15),
            exclude_speeches=settings["news"].get("exclude_speeches", True),
            min_impact=settings["news"].get("min_impact", "High")) \
            if settings["news"].get("enabled") else {"blackout": {"active": False}}
        if news.get("blackout", {}).get("active") \
                and settings["news"].get("block_trades_in_blackout"):
            b = news["blackout"]
            lock_reasons.append(
                f"News blackout: {b['event']} "
                + (f"in {b['in_sec'] // 60}m {b['in_sec'] % 60}s."
                   if b["phase"] == "before"
                   else f"released {abs(b['in_sec']) // 60}m ago.")
                + " Spreads and slippage around red-folder USD releases are how "
                  "daily loss limits get breached. New trades blocked.")

        killstate = ks.state()
        if killstate["active"]:
            lock_reasons.insert(0, (
                f"KILL SWITCH ACTIVE — {killstate['remaining_sec'] // 3600}h "
                f"{killstate['remaining_sec'] % 3600 // 60}m remaining. "
                "You locked yourself out. No new trades."))

        today_str = stats.server_today().isoformat()
        if state["goal_reached"]:
            db.set_daily_flag(today_str, goal_reached=1)
        if state["loss_limit_hit"]:
            db.set_daily_flag(today_str, loss_limit_hit=1)

        self._detect_external_activity(positions, state, settings, days)
        self._store_new_closes(deals)
        if mt5c.READ_ONLY:   # track-only desk: observe, never enforce
            ks_enforcing, manage_report, bots_flattening = False, [], False
            enforce_max_trades = enforce_daily_loss = False
        else:
            ks_enforcing = self._enforce_killswitch(positions, settings, account,
                                                    killstate)
            self._enforce_profit_target(positions, settings, account)
            manage_report = self._auto_manage(positions, settings, account,
                                              killstate)
            bots_flattening = self._autoclose(positions, state, settings, account)
            enforce_max_trades = self._enforce_max_trades(positions, state, settings, account)
            enforce_daily_loss = self._enforce_daily_loss(positions, state, settings, account)

        now = time.time()
        if now - self._last_snapshot > SNAPSHOT_EVERY:
            db.add_snapshot(account["balance"], account["equity"],
                            account["margin"], account["floating_pnl"],
                            len(positions))
            self._last_snapshot = now

        pnl = stats.pnl_summary(days)
        goals = settings["goals"]

        # most recently traded symbol (open position beats last closed deal)
        last_symbol = None
        last_t = 0
        for d in deals:
            if d["type"] in stats.TRADE_DEAL_TYPES \
                    and d["entry"] in stats.CLOSING_ENTRIES and d["time"] > last_t:
                last_t, last_symbol = d["time"], d["symbol"]
        for p in positions:
            if p["time"] > last_t:
                last_t, last_symbol = p["time"], p["symbol"]

        def goal_progress(target, current):
            target = float(target or 0)
            return {"target": target, "current": round(current, 2),
                    "pct": round(min(current / target * 100, 100), 1)
                           if target > 0 and current > 0 else 0.0,
                    "reached": target > 0 and current >= target}

        self.latest = {
            "connected": True,
            "ts": now,
            "account": account,
            "live_guard": guard,
            "deposit": deposit,
            "pnl": {**pnl, "daily_total": state["daily_total"],
                    "realized_today": state["realized_today"],
                    "floating": state["floating"]},
            "day": state,
            "goals": {
                "daily": goal_progress(goals.get("daily"), state["daily_total"]),
                "weekly": goal_progress(goals.get("weekly"), pnl["weekly"]),
                "monthly": goal_progress(goals.get("monthly"), pnl["monthly"]),
                "lock_on_goal": bool(settings.get("lock_on_goal")),
            },
            "exposure": calc.exposure(positions, account),
            # H4 boundaries are a property of the BROKER's clock, so this is the
            # same countdown for every symbol on the server -- gold is used only
            # because it is reliably quoted, which is what makes the staleness
            # check meaningful.
            "candle": _candle_clock(),
            "positions": positions,
            # newest closes today: the browser sounds TP / SL / close on any it has not heard
            "closes_recent": [
                {k: c.get(k) for k in ("ticket", "position_id", "symbol", "pnl", "reason", "comment", "time")}
                for c in sorted(days.get(stats.server_today(), {}).get("closes", []),
                                key=lambda c: c["time"], reverse=True)[:8]],
            "last_symbol": last_symbol,
            "warnings": warnings,
            "intermarket": im,
            "news": news,
            "manage": {
                "enabled": bool(settings["manage"].get("enabled")),
                "dry_run": bool(settings["manage"].get("dry_run")),
                "acted": manage_report,
                "positions": manager.preview(
                    positions, settings,
                    lambda p: self._autoclose_scope(p, settings["autoclose"]))
                if settings["manage"].get("enabled") else [],
            },
            "killswitch": {**killstate, "enforcing": ks_enforcing},
            "locked": {"locked": bool(lock_reasons), "reasons": lock_reasons},
            "autoclose": {"enabled": bool(settings["autoclose"].get("enabled")),
                          "armed": settings["autoclose"].get("enabled")
                                   and guard is None,
                          "close_after_max_trades":
                              bool(settings["autoclose"].get("close_after_max_trades")),
                          "max_trades_enforcing": enforce_max_trades,
                          "close_new_after_daily_loss":
                              bool(settings["autoclose"].get("close_new_after_daily_loss")),
                          "daily_loss_enforcing": enforce_daily_loss,
                          "include_bots_at_daily_loss":
                              bool(settings["autoclose"].get("include_bots_at_daily_loss")),
                          "bots_flattening": bots_flattening},
        }

        for w in warnings:
            if w["level"] in ("danger", "warning"):
                self._log_warn_once(w["code"], w["message"],
                                    severity=w["level"])

    # ---------- external (terminal-placed) trade detection ----------
    def _detect_external_activity(self, positions, state, settings, days):
        ac = settings["autoclose"]
        tickets = {p["ticket"] for p in positions
                   if p["magic"] not in set(ac.get("ignore_magics") or [])}
        new = tickets - self._prev_tickets
        first_run = not self._prev_tickets and not self._known_deal_tickets
        self._prev_tickets = tickets
        if not new or first_run:
            return
        rules = settings["risk"]
        today_str = stats.server_today().isoformat()
        by_ticket = {p["ticket"]: p for p in positions}
        for t in new:
            p = by_ticket[t]
            src = "dashboard" if p["magic"] == db.DASHBOARD_MAGIC else "terminal"
            if src == "dashboard":
                continue  # dashboard trades were already validated + logged
            if state["loss_limit_hit"] and rules.get("block_after_daily_loss", True):
                db.log_event("violation_after_loss_limit",
                             f"Trade opened on {p['symbol']} AFTER the daily loss "
                             "limit was hit (placed outside the dashboard).",
                             severity="danger", symbol=p["symbol"],
                             details={"ticket": t, "volume": p["volume"]})
                db.bump_violation(today_str)
            if state["goal_reached"] and rules.get("warn_after_goal", True):
                self._log_warn_once(
                    "trade_after_goal",
                    f"Trade opened on {p['symbol']} after the daily goal was "
                    "reached. Goal completed — stop trading recommended.",
                    severity="warning", symbol=p["symbol"])
            llc = state["last_loss_close"]
            cooldown = float(rules.get("revenge_cooldown_min") or 0)
            if llc and cooldown > 0 and (p["time"] - llc["time"]) / 60.0 < cooldown:
                db.log_event("revenge_trade",
                             f"Possible revenge trade: {p['symbol']} opened "
                             f"{(p['time'] - llc['time']) / 60.0:.0f} min after a "
                             f"{llc['pnl']:+.2f} loss on {llc['symbol']}.",
                             severity="warning", symbol=p["symbol"],
                             details={"ticket": t})
                db.bump_violation(today_str)
            # oversized lot straight from the terminal
            prefix, srule = riskmod.symbol_rule_for(p["symbol"], rules)
            acct = self.latest.get("account") if isinstance(self.latest, dict) else None
            bal = acct["balance"] if acct else 0
            if srule and bal:
                per100 = float(srule.get("max_lot_per_100_balance") or 0)
                allowed = bal / 100.0 * per100 if per100 > 0 else 0
                if allowed and p["volume"] > allowed:
                    db.log_event(
                        "oversized_lot",
                        f"DANGER: {p['volume']} lots {p['symbol']} opened on a "
                        f"${bal:.2f} account (safe cap {allowed:.2f}).",
                        severity="danger", symbol=p["symbol"],
                        details={"ticket": t})
                    db.bump_violation(today_str)

    def _store_new_closes(self, deals):
        for d in deals:
            if d["type"] in stats.TRADE_DEAL_TYPES and d["entry"] in stats.CLOSING_ENTRIES \
                    and d["ticket"] not in self._known_deal_tickets:
                self._known_deal_tickets.add(d["ticket"])
                db.store_trade_snapshot({
                    "ticket": d["ticket"], "ts": d["time"], "symbol": d["symbol"],
                    # a closing deal is the OPPOSITE side of the position it closes
                    "side": "sell" if d["type"] == 0 else "buy",
                    "volume": d["volume"], "price": d["price"],
                    "pnl": stats.deal_pnl(d), "commission": d["commission"],
                    "swap": d["swap"], "magic": d["magic"], "comment": d["comment"]})

    # ---------- auto close ----------
    def _autoclose(self, positions, state, settings, account):
        ac = settings["autoclose"]
        if not ac.get("enabled"):
            return
        if riskmod.live_guard(account):
            return  # never auto-trade a real account without the explicit env opt-in
        rules = settings["risk"]
        max_per_trade = float(rules.get("max_loss_per_trade") or 0)

        daily_hit = state["loss_limit_hit"]
        close_all = bool(ac.get("close_all_at_daily_loss")) and daily_hit
        # circuit breaker: at the daily loss limit, also flatten bot/ignored
        # positions (the ones _autoclose_scope normally protects)
        flatten_bots = bool(ac.get("include_bots_at_daily_loss")) and daily_hit

        for p in positions:
            in_scope = self._autoclose_scope(p, ac)
            floating = p["profit"] + p["swap"]
            hit_per_trade = in_scope and max_per_trade > 0 and floating <= -max_per_trade
            close_managed = in_scope and (hit_per_trade or close_all)
            close_bot = (not in_scope) and flatten_bots
            if not (close_managed or close_bot):
                continue
            if hit_per_trade:
                reason = (f"floating {floating:+.2f} breached the "
                          f"${max_per_trade:.2f} per-trade max loss")
            elif close_bot:
                reason = (f"daily loss limit reached ({state['daily_total']:+.2f}); "
                          "flatten-all incl. bots is enabled")
            else:
                reason = (f"daily loss limit reached ({state['daily_total']:+.2f}); "
                          "close-all is enabled")
            ok, msg, details = mt5c.close_position(p["ticket"], comment="auto-close")
            db.log_event(
                "auto_close",
                f"AUTO-CLOSED {p['symbol']} #{p['ticket']} ({p['side']} "
                f"{p['volume']} lots): {reason}. Result: {msg}",
                severity="danger" if ok else "warning",
                symbol=p["symbol"],
                details={"ticket": p["ticket"], "floating": floating,
                         "reason": reason, "ok": ok, "result": details})
            if ok:
                self.invalidate_deals()
        return flatten_bots

    # ---------- max-trades-per-day hard stop ----------
    def _enforce_max_trades(self, positions, state, settings, account):
        """When the 'close after max trades' toggle is on and the daily trade
        cap is hit, auto-close any position opened AFTER the cap — the ones
        already open when it was reached are grandfathered (left alone).
        Returns True while actively enforcing (for the UI banner)."""
        ac = settings["autoclose"]
        if not ac.get("close_after_max_trades"):
            self._maxtrade_grandfathered = None
            return False
        if riskmod.live_guard(account):
            return False
        max_trades = int(settings["risk"].get("max_trades_per_day") or 0)
        if max_trades <= 0 or state["trades_today"] < max_trades:
            self._maxtrade_grandfathered = None   # under the cap → nothing to do
            return False

        # first tick over the cap: grandfather everything currently open
        if self._maxtrade_grandfathered is None:
            self._maxtrade_grandfathered = {p["ticket"] for p in positions}
            db.log_event(
                "max_trades_enforce_on",
                f"Daily trade cap reached ({state['trades_today']}/{max_trades}). "
                "Auto-close of NEW trades armed — any position opened now is "
                "closed immediately.", severity="warning")

        for p in positions:
            if p["ticket"] in self._maxtrade_grandfathered:
                continue
            if not self._autoclose_scope(p, ac):
                continue  # never touch the bots
            ok, msg, details = mt5c.close_position(p["ticket"], comment="max-trades close")
            if ok:
                db.log_event(
                    "auto_close_max_trades",
                    f"AUTO-CLOSED {p['symbol']} #{p['ticket']} ({p['side']} "
                    f"{p['volume']} lots): opened after the daily trade cap "
                    f"({state['trades_today']}/{max_trades}). Step away.",
                    severity="danger", symbol=p["symbol"],
                    details={"ticket": p["ticket"], "result": details})
                self.invalidate_deals()
            else:
                self._log_warn_once(
                    "auto_close_max_trades_fail",
                    f"Could not auto-close {p['symbol']} #{p['ticket']} "
                    f"(over trade cap): {msg}",
                    severity="warning", symbol=p["symbol"])
        return True

    # ---------- daily-loss hard stop ----------
    def _enforce_daily_loss(self, positions, state, settings, account):
        """When the 'close new trades after daily loss' toggle is on and the net
        daily loss limit is hit, auto-close any position opened AFTER the limit —
        the ones already open when it was reached are grandfathered. Returns True
        while actively enforcing (for the UI banner). Complements
        close_all_at_daily_loss (which flattens the grandfathered ones too)."""
        ac = settings["autoclose"]
        if not ac.get("close_new_after_daily_loss"):
            self._dailyloss_grandfathered = None
            return False
        if riskmod.live_guard(account):
            return False
        if not state["loss_limit_hit"]:
            self._dailyloss_grandfathered = None   # net recovered / under limit
            return False
        max_daily = float(settings["risk"].get("max_daily_loss") or 0)

        if self._dailyloss_grandfathered is None:
            self._dailyloss_grandfathered = {p["ticket"] for p in positions}
            db.log_event(
                "daily_loss_enforce_on",
                f"Daily loss limit hit ({state['daily_total']:+.2f} vs "
                f"-{max_daily:.2f}). Auto-close of NEW trades armed — any position "
                "opened now is closed immediately.", severity="danger")

        for p in positions:
            if p["ticket"] in self._dailyloss_grandfathered:
                continue
            if not self._autoclose_scope(p, ac):
                continue  # never touch the bots
            ok, msg, details = mt5c.close_position(p["ticket"], comment="daily-loss close")
            if ok:
                db.log_event(
                    "auto_close_daily_loss",
                    f"AUTO-CLOSED {p['symbol']} #{p['ticket']} ({p['side']} "
                    f"{p['volume']} lots): opened after the daily loss limit "
                    f"({state['daily_total']:+.2f} vs -{max_daily:.2f}). Step away.",
                    severity="danger", symbol=p["symbol"],
                    details={"ticket": p["ticket"], "result": details})
                self.invalidate_deals()
            else:
                self._log_warn_once(
                    "auto_close_daily_loss_fail",
                    f"Could not auto-close {p['symbol']} #{p['ticket']} "
                    f"(over daily loss): {msg}",
                    severity="warning", symbol=p["symbol"])
        return True


monitor = Monitor()
