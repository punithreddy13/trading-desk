"""P&L aggregation: deposit baseline, daily/weekly/monthly stats, calendar, analytics.

Deals are grouped into local-machine calendar days (Exness server time is ~UTC,
so epoch timestamps convert cleanly; day boundaries follow this PC's clock).

A "trade" = a closing deal (entry OUT / INOUT / OUT_BY). P&L per deal includes
profit + commission + swap + fee. Entry-deal commissions are folded into the
day's P&L so totals reconcile with the account statement.
"""
import calendar as pycal
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from . import database as db
from . import mt5_client as mt5c

DEAL_TYPE_BALANCE = 2
ENTRY_IN = 0
CLOSING_ENTRIES = (1, 2, 3)  # out, inout, out_by
TRADE_DEAL_TYPES = (0, 1)    # buy, sell
# Non-trade deals that move the BALANCE: deposit/withdrawal (2), charge (4), correction (5 --
# Exness folds archived old trades into one, e.g. "Archived deals" -16750.93), bonus (6),
# commissions/agent/interest (7-12), dividends/tax (15-17). Credit (3) is not balance.
BALANCE_FLOW_TYPES = (2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16, 17)


def is_archived_trades(d):
    """Exness archives old deals and leaves ONE correction (type 5, comment "Archived deals")
    holding their net result. It is TRADING P&L whose individual trades are gone, not a
    deposit or withdrawal, so it must count toward P&L rather than balance flow."""
    return d.get("type") == 5 and "archiv" in (d.get("comment") or "").lower()


def is_money_flow(d):
    """A real deposit/withdrawal/fee-type balance change (not trading, not archived trades)."""
    return d.get("type") in BALANCE_FLOW_TYPES and not is_archived_trades(d)


# ---- THE trading day ------------------------------------------------------
# MT5 stamps every deal, bar and tick with the BROKER SERVER's wall clock,
# encoded as if it were UTC. Reading those through the machine's own zone
# (datetime.fromtimestamp) made the trading day depend on where the desk ran:
# a VM at UTC+8 rolled its "day" over at 16:00 broker time, filed the
# afternoon's trades under tomorrow, and reported a day that ran from
# yesterday 17:14 to today 15:29. Today's P&L stopped moving because new
# trades were no longer "today". The daily-loss cap, the trade-count cap and
# the revenge cooldown all keyed off the same broken day.
#
# One definition, everywhere: the SERVER's calendar date. Decode the stamp as
# UTC and take the date -- no local zone involved, identical on every machine.

def _day(ts):
    """Broker-server calendar date of a server-stamped epoch."""
    return datetime.fromtimestamp(ts, timezone.utc).date()


def server_today():
    """The broker's current date, from the terminal's own clock.

    Uses the newest tick (a server stamp) while the market is live. When the
    feed is closed the tick is stale, so fall back to wall-clock plus the
    last offset that was observed to be plausible; before any observation,
    UTC -- which is at most three hours off the server here and only matters
    in the 21:00-00:00 UTC window."""
    return mt5c.server_now_date()


def deal_pnl(d):
    return d["profit"] + d["commission"] + d["swap"] + d["fee"]


def fetch_deals(days_back=400):
    """Deal history, or None on a transient MT5 failure (callers keep their cache)."""
    since = datetime.now() - timedelta(days=days_back)
    return mt5c.deals(since)


def deposit_baseline(deals, balance, settings):
    """Baseline balance to measure growth from.

    auto: profit-since = sum of trading P&L after the latest deposit;
          baseline = current balance minus that (absorbs later withdrawals).
    manual: user-set starting balance.
    """
    if settings.get("starting_balance_mode") == "manual":
        base = float(settings.get("starting_balance_manual") or 0)
        profit = balance - base if base else 0.0
        return {
            "source": "manual", "baseline": base,
            "latest_deposit_amount": None, "latest_deposit_time": None,
            "profit_since": profit,
            "growth_pct": (profit / base * 100) if base > 0 else 0.0,
        }

    # ignore tiny balance credits (rebates/adjustments) so a $0.28 rebate
    # doesn't reset the baseline; threshold configurable in settings
    min_dep = float(settings.get("min_deposit_detect") or 1.0)
    deposits = [d for d in deals
                if d["type"] == DEAL_TYPE_BALANCE and d["profit"] >= min_dep]
    if not deposits:
        return {"source": "auto", "baseline": balance,
                "latest_deposit_amount": None, "latest_deposit_time": None,
                "profit_since": 0.0, "growth_pct": 0.0}
    latest = max(deposits, key=lambda d: d["time"])
    trading_pnl_since = sum(
        deal_pnl(d) for d in deals
        if d["type"] in TRADE_DEAL_TYPES and d["time"] >= latest["time"])
    baseline = balance - trading_pnl_since
    return {
        "source": "auto",
        "baseline": round(baseline, 2),
        "latest_deposit_amount": latest["profit"],
        "latest_deposit_time": latest["time"],
        "profit_since": round(trading_pnl_since, 2),
        "growth_pct": round(trading_pnl_since / baseline * 100, 2) if baseline > 0 else 0.0,
    }


# A bot that names its setup in the order comment ("GSP9 PDVA bo") leaves it on the position's OPENING
# deal; the closing deal carries the broker's text ("[sl 4069.22]") or nothing. These opening comments
# are this desk's own bookkeeping, not a setup.
_NOT_SETUP = re.compile(r"^(copy:\d+|risk-dash.*|copy-close|auto-close|.*\bclose|\[(sl|tp|so)\b.*)$", re.I)
_COPY = re.compile(r"^copy:(\d+)$")     # Copy Trade's label: copy:<source position ticket> (copier.py)


def setup_of(comment):
    c = (comment or "").strip()
    return "" if not c or _NOT_SETUP.match(c) else c


def daily_buckets(deals):
    """date -> {pnl, trades, entries, lots, wins, losses, biggest_win,
                biggest_loss, closes:[...]}

    Per-trade P&L allocates entry-deal commissions/fees (Exness charges them
    on the IN deal) onto the closes of that position, pro-rata by volume, so
    win/loss classification matches the account statement. Day totals count
    every deal's costs exactly once regardless.
    """
    in_costs = defaultdict(float)     # position_id -> entry commissions+fees
    in_vol = defaultdict(float)       # position_id -> total entry volume
    in_notional = defaultdict(float)  # position_id -> sum(entry price*vol) → VWAP
    in_time = {}                      # position_id -> first entry time
    in_setup = {}                     # position_id -> the opening deal's comment (a bot's setup name)
    in_copy = {}                      # position_id -> source position ticket, for Copy Trade's copies
    out_vol = defaultdict(float)      # position_id -> total closed volume
    for d in deals:
        if d["type"] not in TRADE_DEAL_TYPES:
            continue
        pid = d["position_id"]
        if d["entry"] == ENTRY_IN:
            in_costs[pid] += d["commission"] + d["fee"]
            in_vol[pid] += d["volume"]
            in_notional[pid] += d["price"] * d["volume"]
            if pid not in in_time or d["time"] < in_time[pid]:
                in_time[pid] = d["time"]
                in_setup[pid] = setup_of(d.get("comment"))
                m = _COPY.match((d.get("comment") or "").strip())
                if m:
                    in_copy[pid] = int(m.group(1))
        elif d["entry"] in CLOSING_ENTRIES:
            out_vol[pid] += d["volume"]

    days = defaultdict(lambda: {"pnl": 0.0, "gross": 0.0, "trades": 0, "entries": 0,
                                "lots": 0.0, "wins": 0, "losses": 0,
                                "biggest_win": 0.0, "biggest_loss": 0.0,
                                "closes": []})
    for d in deals:
        if d["type"] not in TRADE_DEAL_TYPES:
            continue
        day = days[_day(d["time"])]
        pnl = deal_pnl(d)
        day["pnl"] += pnl
        # GROSS = raw trade result. NET (above) also carries commission, swap
        # and fees. The calendar can show either; they diverge most on a
        # high-frequency account, which is exactly where it matters.
        day["gross"] += d["profit"]
        if d["entry"] == ENTRY_IN:
            day["entries"] += 1
        if d["entry"] in CLOSING_ENTRIES:
            pid = d["position_id"]
            alloc = (in_costs[pid] * d["volume"] / out_vol[pid]
                     if out_vol.get(pid) else 0.0)
            trade_pnl = pnl + alloc
            day["trades"] += 1
            day["lots"] += d["volume"]
            if trade_pnl >= 0:
                day["wins"] += 1
                day["biggest_win"] = max(day["biggest_win"], trade_pnl)
            else:
                day["losses"] += 1
                day["biggest_loss"] = min(day["biggest_loss"], trade_pnl)
            day["closes"].append({
                "ticket": d["ticket"], "time": d["time"],
                "symbol": d["symbol"], "volume": d["volume"],
                "pnl": round(trade_pnl, 2), "magic": d["magic"],
                "price": d["price"], "comment": d["comment"],
                "setup": in_setup.get(pid, ""),
                "copy_of": in_copy.get(pid),
                "reason": d.get("reason"),
                "position_id": pid,
                # for MFE/MAE: position side is opposite the closing deal type
                "side": "sell" if d["type"] == 0 else "buy",
                "entry_time": in_time.get(pid),
                "entry_price": (round(in_notional[pid] / in_vol[pid], 6)
                                if in_vol.get(pid) else None)})
    for v in days.values():
        v["pnl"] = round(v["pnl"], 2)
        v["gross"] = round(v["gross"], 2)
        v["lots"] = round(v["lots"], 2)
    return days


def period_pnl(days, start: date, end: date):
    return round(sum(v["pnl"] for k, v in days.items() if start <= k <= end), 2)


def pnl_summary(days):
    today = server_today()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    t = days.get(today, {})
    return {
        "daily": t.get("pnl", 0.0),
        "weekly": period_pnl(days, week_start, today),
        "monthly": period_pnl(days, month_start, today),
        "today_trades": t.get("trades", 0),
        "today_lots": t.get("lots", 0.0),
    }


def month_calendar(days, year, month, daily_goal):
    """Day cells + weekly summary cards for one month (weeks run Mon-Sun)."""
    first = date(year, month, 1)
    last = date(year, month, pycal.monthrange(year, month)[1])
    date_strs = [date(year, month, dd).isoformat() for dd in range(1, last.day + 1)]
    flags = db.get_daily_flags(date_strs)

    cells = []
    for dd in range(1, last.day + 1):
        d = date(year, month, dd)
        v = days.get(d)
        f = flags.get(d.isoformat(), {})
        cells.append({
            "date": d.isoformat(), "day": dd, "weekday": d.weekday(),
            "trades": v["trades"] if v else 0,
            "pnl": v["pnl"] if v else 0.0,
            "gross": round(v["gross"], 2) if v else 0.0,
            "wins": v["wins"] if v else 0,
            "losses": v["losses"] if v else 0,
            "lots": v["lots"] if v else 0.0,
            "has_activity": bool(v and (v["trades"] or abs(v["pnl"]) > 0.005)),
            "goal_reached": f.get("goal_reached", False) or bool(
                v and daily_goal > 0 and v["pnl"] >= daily_goal),
            "violations": f.get("violations", 0),
            "loss_limit_hit": f.get("loss_limit_hit", False),
        })

    weeks = []
    cursor = first - timedelta(days=first.weekday())  # Monday of first week
    while cursor <= last:
        wk_end = cursor + timedelta(days=6)
        # sum the FULL Mon-Sun range (cards label the full range, so weeks
        # straddling month edges must include the out-of-month days)
        week_days = [cursor + timedelta(days=i) for i in range(7)]
        vals = [days[d] for d in week_days if d in days]
        weeks.append({
            "start": cursor.isoformat(), "end": wk_end.isoformat(),
            "pnl": round(sum(v["pnl"] for v in vals), 2),
            "trading_days": sum(1 for v in vals if v["trades"] > 0),
            "trades": sum(v["trades"] for v in vals),
            "lots": round(sum(v["lots"] for v in vals), 2),
            "biggest_win": round(max((v["biggest_win"] for v in vals), default=0.0), 2),
            "biggest_loss": round(min((v["biggest_loss"] for v in vals), default=0.0), 2),
        })
        cursor = wk_end + timedelta(days=1)

    # headline KPIs for the month, computed from the SAME cells the grid draws
    # so the header can never disagree with the squares underneath it
    active = [c for c in cells if c["has_activity"]]
    wins = sum(c["wins"] for c in cells)
    losses = sum(c["losses"] for c in cells)
    summary = {
        "net": round(sum(c["pnl"] for c in cells), 2),
        "gross": round(sum(c["gross"] for c in cells), 2),
        "trades": sum(c["trades"] for c in cells),
        "lots": round(sum(c["lots"] for c in cells), 2),
        "wins": wins,
        "losses": losses,
        # win rate is per TRADE, never per day -- a 60% day rate with a 30%
        # trade rate is a different account entirely
        "win_rate": round(wins / (wins + losses) * 100, 1) if (wins + losses) else None,
        "green_days": sum(1 for c in active if c["pnl"] > 0),
        "red_days": sum(1 for c in active if c["pnl"] < 0),
        "flat_days": sum(1 for c in active if c["pnl"] == 0),
        "trading_days": len(active),
        "best_day": max((c for c in active), key=lambda c: c["pnl"], default=None),
        "worst_day": min((c for c in active), key=lambda c: c["pnl"], default=None),
    }
    return {"year": year, "month": month, "days": cells, "weeks": weeks,
            "summary": summary,
            "server_today": server_today().isoformat(),
            "month_pnl": period_pnl(days, first, last)}


def year_calendar(days, year):
    """P&L per month for the year strip. Months with no activity stay blank
    rather than reading as a flat zero -- an untraded month is not a break-even
    month, and colouring it neutral-green would imply it was."""
    out = []
    for m in range(1, 13):
        first = date(year, m, 1)
        last = date(year, m, pycal.monthrange(year, m)[1])
        vals = [v for k, v in days.items() if first <= k <= last]
        traded = [v for v in vals if v["trades"] > 0]
        out.append({
            "month": m,
            "net": round(sum(v["pnl"] for v in vals), 2) if traded else None,
            "gross": round(sum(v["gross"] for v in vals), 2) if traded else None,
            "trades": sum(v["trades"] for v in vals),
            "trading_days": len(traded),
        })
    vals = [m["net"] for m in out if m["net"] is not None]
    return {"year": year, "months": out,
            "net": round(sum(vals), 2) if vals else 0.0,
            "max_abs": max((abs(v) for v in vals), default=0.0)}


def analytics(days):
    all_closes = [c for v in days.values() for c in v["closes"]]
    wins = [c["pnl"] for c in all_closes if c["pnl"] >= 0]
    losses = [c["pnl"] for c in all_closes if c["pnl"] < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))

    # current streak over closes ordered by time
    ordered = sorted(all_closes, key=lambda c: c["time"])
    streak = 0
    for c in reversed(ordered):
        s = 1 if c["pnl"] >= 0 else -1
        if streak == 0:
            streak = s
        elif (streak > 0) == (s > 0):
            streak += s
        else:
            break

    day_items = [(k, v) for k, v in days.items() if v["trades"] > 0]
    best = max(day_items, key=lambda kv: kv[1]["pnl"], default=None)
    worst = min(day_items, key=lambda kv: kv[1]["pnl"], default=None)

    return {
        "trading_days": len(day_items),
        "total_trades": len(all_closes),
        "total_lots": round(sum(c["volume"] for c in all_closes), 2),
        "total_pnl": round(sum(c["pnl"] for c in all_closes), 2),
        "biggest_win": round(max(wins, default=0.0), 2),
        "biggest_loss": round(min(losses, default=0.0), 2),
        "win_rate": round(len(wins) / len(all_closes) * 100, 1) if all_closes else 0.0,
        "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "current_streak": streak,
        "best_day": {"date": best[0].isoformat(), "pnl": best[1]["pnl"]} if best else None,
        "worst_day": {"date": worst[0].isoformat(), "pnl": worst[1]["pnl"]} if worst else None,
    }


def journal(days, limit_days=30):
    out = []
    for d in sorted(days.keys(), reverse=True)[:limit_days]:
        v = days[d]
        if not v["closes"] and abs(v["pnl"]) < 0.005:
            continue
        out.append({"date": d.isoformat(), "pnl": v["pnl"], "trades": v["trades"],
                    "lots": v["lots"],
                    "closes": sorted(v["closes"], key=lambda c: c["time"], reverse=True)})
    return out


# ---------------------------------------------------------------- score

# Six axes, each normalised to 0-5, averaged into one headline number.
#
# These thresholds are OURS. FundingPips publishes a score with the same axis
# names but not its formula, so this will not reproduce their figure and does
# not try to -- it is an internal read on the same six qualities. Every band is
# stated here so a number can always be traced back to why.
#
#            axis      0/5 at        5/5 at     meaning
SCORE_BANDS = {
    "wr":        (20.0,  60.0),   # win rate %
    "rr":        (0.5,    3.0),   # avg win / avg loss
    "consistency": (60.0, 20.0),  # best day as % of total profit -- LOWER better
    "calmar":    (0.0,    3.0),   # return % / max drawdown %
    "sl_usage":  (0.0,  100.0),   # % of positions carrying a stop
    "daily_return": (0.0,  1.0),  # mean daily return %
}
SCORE_MAX = 5.0


def _band(value, lo, hi):
    """Map a raw metric onto 0..SCORE_MAX. Handles inverted bands (lo > hi)."""
    if value is None:
        return None
    if lo == hi:
        return 0.0
    t = (value - lo) / (hi - lo)
    return round(max(0.0, min(1.0, t)) * SCORE_MAX, 2)


def max_drawdown(days):
    """Peak-to-trough of the cumulative daily P&L curve, in account currency."""
    run = peak = 0.0
    dd = 0.0
    for d in sorted(days):
        run += days[d]["pnl"]
        peak = max(peak, run)
        dd = min(dd, run - peak)
    return round(abs(dd), 2)


DEAL_REASON_SL = 4


def sl_usage(deals):
    """Share of positions that carried a stop loss, and how many got it only AFTER entry.

    A position counts as protected when ANY of these shows a stop:
      * its opening order had an sl (placed with the trade),
      * it was closed BY its stop-loss (deal reason SL) -- the stop was added later,
        e.g. by a bot that opens naked and sets/trails the stop afterwards. The
        order history never shows those: MT5 keeps the sl the order was SENT with,
        so reading orders alone said "0 of 1457" on an Exness bot that closed 87%
        of its trades on a stop,
      * it is still open and has an sl now.
    A position closed some other way whose stop was never hit can't be seen, so this
    is a floor, not an exact count.
    """
    entries = {d["position_id"] for d in deals
               if d["type"] in TRADE_DEAL_TYPES and d["entry"] == ENTRY_IN and d["position_id"]}
    by_sl = {d["position_id"] for d in deals
             if d["type"] in TRADE_DEAL_TYPES and d["entry"] in CLOSING_ENTRIES
             and d.get("reason") == DEAL_REASON_SL}
    on_entry = set()
    try:
        import MetaTrader5 as mt5
        orders = mt5.history_orders_get(datetime.now() - timedelta(days=400),
                                        datetime.now() + timedelta(days=1)) or []
        on_entry = {o.position_id for o in orders if getattr(o, "position_id", 0) and getattr(o, "sl", 0)}
    except Exception:
        pass
    open_sl = {p["ticket"] for p in (mt5c.positions() or []) if p.get("sl")}
    seen = entries | {p["ticket"] for p in (mt5c.positions() or [])}
    if not seen:
        return None, 0, 0, 0
    protected = seen & (on_entry | by_sl | open_sl)
    later = len(protected - on_entry)
    return round(len(protected) / len(seen) * 100, 1), len(protected), len(seen), later


def balance_path(deals, current_balance):
    """Every balance-moving deal in time order, with the balance just BEFORE it.

    Walked back from today's real balance, so deposits, withdrawals and broker
    corrections are all in it and the path ends exactly on the account."""
    ds = sorted((d for d in deals if d["type"] in TRADE_DEAL_TYPES or d["type"] in BALANCE_FLOW_TYPES),
                key=lambda d: (d["time"], d["ticket"]))
    delta = lambda d: deal_pnl(d) if d["type"] in TRADE_DEAL_TYPES else d["profit"]
    bal = float(current_balance) - sum(delta(d) for d in ds)
    out = []
    for d in ds:
        x = delta(d)
        out.append((d, bal, x))
        bal += x
    return out


def trading_curve(path):
    """Time-weighted (compounded) return and max drawdown of the TRADING only.

    Each trade moves an index by its P&L as a fraction of the balance it was made
    on, so deposits and withdrawals neither inflate the return nor hide a loss:
    losing a whole small account is a 100% drawdown even if a bigger deposit came
    after it. Returns (twr_pct, max_dd_pct, max_dd_money, peak_t, trough_t)."""
    idx = peak = 1.0
    dd_pct, peak_t, worst = 0.0, None, (None, None)
    run = run_peak = dd_money = 0.0
    for d, bal_before, x in path:
        if d["type"] not in TRADE_DEAL_TYPES:
            continue
        if bal_before > 0:
            idx = max(0.0, idx * (1 + x / bal_before))
        run += x
        run_peak = max(run_peak, run)
        dd_money = min(dd_money, run - run_peak)
        if idx >= peak:
            peak, peak_t = idx, d["time"]
        elif peak > 0 and (1 - idx / peak) * 100 > dd_pct:
            dd_pct, worst = (1 - idx / peak) * 100, (peak_t, d["time"])
    return round((idx - 1) * 100, 2), round(dd_pct, 2), round(abs(dd_money), 2), worst[0], worst[1]


def score(days, deals, balance, min_trades=20, min_days=10, current_balance=None):
    """The six-axis quality read shown on the Overview.

    Returns raw metrics AND their 0-5 scores, plus an explicit `reliable` flag:
    six trading days of scalping is not a track record, and a confident 2.9 off
    a handful of days would be a false read dressed up as a measurement.

    Calmar and Daily Return are measured on the REAL balance path (every deposit,
    withdrawal and correction), not against today's balance: dividing all history's
    profit by the latest deposit made a 100% wipe of an earlier, smaller deposit read
    as a 4% drawdown.
    """
    an = analytics(days)
    traded = [v for v in days.values() if v["trades"] > 0]
    total_profit = an["total_pnl"]

    wr = an["win_rate"]
    rr = (round(an["avg_win"] / abs(an["avg_loss"]), 2)
          if an["avg_loss"] else None)

    best = an["best_day"]["pnl"] if an["best_day"] else 0.0
    consistency = (round(best / total_profit * 100, 1)
                   if total_profit > 0 and best > 0 else None)

    path = balance_path(deals, current_balance if current_balance is not None else balance)
    ret_pct, dd_pct, dd, dd_from, dd_to = trading_curve(path)
    calmar = round(ret_pct / dd_pct, 2) if dd_pct > 0 else None
    fmt_d = lambda t: _day(t).strftime("%b %d") if t else "?"
    calmar_detail = ("%+.1f%% compounded return against %.1f%% max drawdown (%s%s, closed trades)"
                     % (ret_pct, dd_pct, fmt_d(dd_from),
                        "" if _day(dd_from or 0) == _day(dd_to or 0) else " → " + fmt_d(dd_to))
                     if dd_pct > 0 else "%+.1f%% compounded return, no drawdown yet" % ret_pct)

    slu, slp, slt, sl_later = sl_usage(deals)

    # each trading day's P&L as a % of the balance that day started on
    day_start, day_pnl = {}, defaultdict(float)
    for d, bal_before, x in path:
        if d["type"] not in TRADE_DEAL_TYPES:
            continue
        k = _day(d["time"])
        day_start.setdefault(k, bal_before)
        day_pnl[k] += x
    day_ret = {k: day_pnl[k] / day_start[k] * 100 for k in day_pnl if day_start[k] > 0}
    daily_return = round(sum(day_ret.values()) / len(day_ret), 3) if day_ret else None
    worst_day = min(day_ret.items(), key=lambda kv: kv[1]) if day_ret else None

    raw = {"wr": wr, "rr": rr, "consistency": consistency, "calmar": calmar,
           "sl_usage": slu, "daily_return": daily_return}
    scores = {k: _band(raw[k], *SCORE_BANDS[k]) for k in SCORE_BANDS}
    have = [v for v in scores.values() if v is not None]
    overall = round(sum(have) / len(have), 2) if have else None

    reliable = an["total_trades"] >= min_trades and an["trading_days"] >= min_days
    return {
        "overall": overall,
        "max": SCORE_MAX,
        "reliable": reliable,
        "sample": {"trades": an["total_trades"], "days": an["trading_days"],
                   "min_trades": min_trades, "min_days": min_days},
        "axes": [
            {"key": "consistency", "label": "Consistency", "score": scores["consistency"],
             "raw": consistency, "unit": "%", "lower_is_better": True,
             "detail": ("best day is %s%% of all profit" % consistency)
                       if consistency is not None else "no profit to distribute"},
            {"key": "calmar", "label": "Calmar Ratio", "score": scores["calmar"],
             "raw": calmar, "unit": "",
             "detail": calmar_detail},
            {"key": "sl_usage", "label": "SL usage", "score": scores["sl_usage"],
             "raw": slu, "unit": "%",
             "detail": (("at least %d of %d positions had a stop" % (slp, slt)) +
                        (" (%d added after entry)" % sl_later if sl_later else "")) if slt
                       else "no trade history"},
            {"key": "wr", "label": "WR", "score": scores["wr"], "raw": wr, "unit": "%",
             "detail": "%d of %d trades closed positive" % (
                 round(wr / 100 * an["total_trades"]), an["total_trades"])},
            {"key": "rr", "label": "RR", "score": scores["rr"], "raw": rr, "unit": ":1",
             "detail": "avg win %s vs avg loss %s" % (an["avg_win"], an["avg_loss"]),
             # the page formats these as money (so a cent account's $ view converts them)
             "detail_fmt": "avg win %s vs avg loss %s", "detail_money": [an["avg_win"], an["avg_loss"]]},
            {"key": "daily_return", "label": "Daily Return", "score": scores["daily_return"],
             "raw": daily_return, "unit": "%",
             "detail": ("mean of each day's P&L vs that day's opening balance, %d trading days" % len(day_ret)) +
                       ("; worst %s %+.1f%%" % (worst_day[0].strftime("%b %d"), worst_day[1])
                        if worst_day and worst_day[1] < 0 else "")},
        ],
        "stats": {"avg_win": an["avg_win"], "avg_loss": an["avg_loss"],
                  "win_rate": wr, "profit_factor": an["profit_factor"],
                  "max_drawdown": dd, "total_pnl": total_profit},
    }
