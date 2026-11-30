"""SQLite persistence for the risk dashboard.

Stores settings, goal/risk config, audit events (blocked trades, auto-closes,
warnings), daily flags (goal reached / violations — things NOT derivable from
MT5 history), and periodic account snapshots for the equity sparkline.
"""
import json
import sqlite3
import threading
import time
from pathlib import Path

import os as _os
# a second desk (another account) points DESK_DATA_DIR at its own folder
DB_PATH = (Path(_os.environ["DESK_DATA_DIR"]) if _os.environ.get("DESK_DATA_DIR")
           else Path(__file__).resolve().parent.parent / "data") / "dashboard.db"

_lock = threading.Lock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info',
    symbol TEXT,
    message TEXT NOT NULL,
    details TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type);
CREATE TABLE IF NOT EXISTS daily_flags (
    date TEXT PRIMARY KEY,
    goal_reached INTEGER NOT NULL DEFAULT 0,
    loss_limit_hit INTEGER NOT NULL DEFAULT 0,
    violations INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS snapshots (
    ts REAL PRIMARY KEY,
    balance REAL, equity REAL, margin REAL, floating REAL, open_trades INTEGER
);
CREATE TABLE IF NOT EXISTS trade_snapshots (
    deal_ticket INTEGER PRIMARY KEY,
    ts REAL, symbol TEXT, side TEXT, volume REAL, price REAL,
    pnl REAL, commission REAL, swap REAL, magic INTEGER, comment TEXT
);
CREATE TABLE IF NOT EXISTS copy_map (
    src_ticket INTEGER PRIMARY KEY, dst_ticket INTEGER, symbol TEXT, side TEXT,
    src_volume REAL, ratio REAL, status TEXT, note TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS excursions (
    deal_ticket INTEGER PRIMARY KEY,
    mfe_pips REAL, mae_pips REAL, risk_pips REAL
);
CREATE TABLE IF NOT EXISTS margin_observations (
    key TEXT PRIMARY KEY,           -- "<login>:<symbol>"
    login TEXT, symbol TEXT,
    observed_leverage REAL,         -- notional / margin the broker ACTUALLY took
    quoted_leverage REAL,           -- what order_calc_margin claims
    factor REAL,                    -- observed margin / quoted margin
    notional REAL, margin REAL,
    account_leverage REAL,      -- leverage in force when observed
    observed_at REAL
);
CREATE TABLE IF NOT EXISTS killswitch (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    until REAL NOT NULL,
    armed_at REAL NOT NULL,
    reason TEXT,
    flatten_on_arm INTEGER NOT NULL DEFAULT 0,
    close_new INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS prop_days (
    date TEXT PRIMARY KEY,          -- platform day (UTC+3)
    open_balance REAL,
    open_equity REAL,
    recorded_at REAL
);
CREATE TABLE IF NOT EXISTS po3_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,              -- UTC day, NOT the platform day: the PO3
                                    -- model is defined on the 00:00 UTC open
    mode TEXT NOT NULL,             -- paper | live
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    lots REAL,
    entry_ts REAL, entry REAL,
    sl REAL, tp REAL,
    exit_ts REAL, exit REAL,
    reason TEXT,
    risk_price REAL,                -- $ of gold between entry and stop
    pnl_per_lot REAL, pnl_usd REAL, r REAL,
    ticket INTEGER,                 -- MT5 ticket in live mode, NULL in paper
    status TEXT NOT NULL            -- open | closed
);
CREATE INDEX IF NOT EXISTS idx_po3_day ON po3_trades(day);
CREATE TABLE IF NOT EXISTS ema_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    mode TEXT NOT NULL,             -- paper | live
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    lots REAL,
    entry_ts REAL, entry REAL,
    sl REAL, tp REAL,
    exit_ts REAL, exit REAL,
    reason TEXT,
    angle REAL, atr REAL,
    pnl_usd REAL, r REAL,
    ticket INTEGER,
    status TEXT NOT NULL            -- open | closed
);
CREATE INDEX IF NOT EXISTS idx_ema_day ON ema_trades(day);
CREATE TABLE IF NOT EXISTS trade_tags (
    position_id INTEGER PRIMARY KEY,    -- MT5 position id: one tag covers every partial close
    tag TEXT NOT NULL,
    ts REAL
);
"""

DEFAULT_SETTINGS = {
    "starting_balance_mode": "auto",       # auto = latest deposit from history | manual
    "starting_balance_manual": 100.0,
    "min_deposit_detect": 1.0,             # ignore balance credits below this (rebates)
    "goals": {"daily": 500.0, "weekly": 1500.0, "monthly": 4000.0},
    "lock_on_goal": False,                 # hard-block new trades once daily goal reached
    # Personal limits, deliberately TIGHTER than the firm's. The prop rules end
    # the account; these are meant to stop you long before you reach them.
    # Sized for a $50K funded account — rescale if the account size changes.
    "risk": {
        "max_daily_loss": 1000.0,          # 2% — half the firm's 5% daily limit
        "max_loss_per_trade": 500.0,       # 1% per trade
        "max_lot_size": 1.0,               # absolute lot cap for any dashboard order
        "max_trades_per_day": 8,
        "max_lots_per_day": 5.0,
        "max_open_trades": 3,
        "require_stop_loss": True,
        "block_after_daily_loss": True,
        "warn_after_goal": True,
        "revenge_cooldown_min": 10,        # min gap after a losing close before next entry
        "lot_escalation_factor": 2.0,      # warn if new lot > factor * avg of today's lots
        # per-symbol dynamic caps, matched by prefix (XAUUSD matches XAUUSDz/XAUUSDm)
        "symbol_rules": {
            "XAUUSD": {"max_lot_per_100_balance": 0.002, "label": "Gold"},
            "BTCUSD": {"max_lot_per_100_balance": 0.002, "label": "Bitcoin"},
        },
    },
    # ---- PO3 signal bot (see backend/po3_bot.py) ----
    # Ships disabled and in paper mode on purpose. The backtest in
    # sol-scalper/po3-gold failed both null tests, so this runs as a shadow
    # recorder until live behaviour justifies anything more.
    "po3": {
        "enabled": False,
        "mode": "paper",                   # paper | live
        "symbol": "XAUUSD",
        "manip_end_utc": 9,                # manipulation window is 01:00 -> this, UTC
        "flat_hour_utc": 20,               # force flat (UTC)
        "sl_buf": 2.0,                     # $ beyond the sweep extreme
        "rr": 3.0,
        "risk_usd": 250.0,                 # target $ loss at a full stop-out
        "max_lots": 0.5,
        "min_risk": 1.0,                   # skip if the stop is absurdly tight ($)
        "max_risk": 40.0,                  # skip if the stop is absurdly wide ($)
        "poll_sec": 20,
        # Bind the bot to ONE account login. Blank = adopt whatever MT5 is on.
        # This terminal gets switched between accounts; see po3_bot._live_gate.
        "account_login": "",
        "max_bar_age_min": 10,             # newest bar older than this => market closed
        "max_signal_age_min": 15,          # never backfill a setup this stale
        # Second lock on top of mode=="live": even in live mode the bot refuses a
        # non-demo account unless this is explicitly turned on.
        "allow_real_account": False,
    },
    # ---- EMA 9/15 crossover bot (see backend/ema_bot.py) ----
    # A port of Downloads/ema-cross-algo, signal-for-signal identical. That
    # project is recorded as demo-only with a thin edge, so this ships OFF and
    # in paper mode, and the live gate refuses a non-demo account twice over.
    "ema": {
        "enabled": False,
        "mode": "paper",               # paper | live
        "symbols": "XAUUSD",           # comma separated, resolved to broker names
        "timeframe": "M5",
        "ema_fast": 9,
        "ema_slow": 15,
        "atr_len": 14,
        "slope_lb": 5,
        "angle_min": 30.0,             # the reel's "> 30 degrees"
        "angle_scale": 0.26,           # chart height-per-bar in ATR; see ema_bot
        "pullback_k": 6,
        "touch_tol": 0.30,
        "body_min": 0.50,
        "sl_buf": 0.25,
        "rr": 2.0,                     # the "1:2"
        "max_risk_atr": 4.0,
        "risk_usd": 10.0,
        "max_lots": 0.05,
        "poll_sec": 20,
        "account_login": "",
        "allow_real_account": False,
        "max_bar_age_min": 10,
    },
    # ---- automated trade management (see backend/manager.py) ----
    # OFF by default. Two backtests in this repo (vp-algo, xau-scalper) found
    # partial exits and trailing REDUCED expectancy on gold, so none of this is
    # switched on for you.
    "manage": {
        "enabled": False,
        "dry_run": True,               # log what would fire, execute nothing
        "targets": [
            {"label": "1:1", "r": 1.0, "close_pct": 50, "enabled": False},
            {"label": "1:2", "r": 2.0, "close_pct": 100, "enabled": False},
            {"label": "1:3", "r": 3.0, "close_pct": 100, "enabled": False},
        ],
        "break_even": {
            "enabled": False,
            "trigger_r": 1.0,          # move the stop once price reaches this R
            "offset_r": 0.1,           # park it slightly in profit to cover costs
        },
        "trail": {
            "enabled": False,
            "mode": "candle",          # candle (c2c) | r_step | atr
            "timeframe": "M15",
            "buffer_points": 20,       # candle mode: pad beyond the wick
            "distance_r": 1.0,         # r_step mode
            "atr_period": 14,
            "atr_mult": 2.0,
            "start_r": 1.0,            # don't trail before this much is banked
        },
        "cash_out": {
            "enabled": False,
            "amount": 500.0,           # close everything at this floating profit
        },
    },
    # DXY / Oil / Gold watch: alert on a bearish or bullish DXY (also at the open) and when
    # DXY or Oil moves OPPOSITE to Gold while their 60-bar correlation is negative.
    "intermarket": {
        "enabled": True,
        "dxy_pct": 0.10,        # DXY move (15m or since the open) that raises an alert, %
        "gold_pct": 0.15,       # gold opposite move that confirms a pair alert, %
        "oil_pct": 0.40,
        "corr": -0.20,          # alert only when the 60-bar correlation is at or below this
        "nas_pct": 0.30,        # NAS100 15m move that alerts, %
        "nas5_pct": 0.20,       # NAS100 5m move that alerts (the early one), %
        "nas_open_pct": 0.40,   # NAS100 move since the open that alerts, %
        "nas_corr": 0.20,       # NAS-DXY correlation at/above this = "with the dollar"
    },
    "news": {
        "enabled": True,
        "blackout_before_min": 15,
        "blackout_after_min": 15,
        "block_trades_in_blackout": True,  # refuse dashboard orders inside the window
        # "FOMC Member X Speaks" prints no number and buried the real releases
        "exclude_speeches": True,
        # minimum ForexFactory folder colour: High (red) | Medium | Low.
        # Tier-1 names still promote Medium (Retail Sales is orange but matters).
        "min_impact": "High",
    },
    # One-shot "bank it" target: when equity (or floating P&L) reaches `value`,
    # close EVERY open position, then disarm so it can't fire twice.
    "profit_target": {
        "enabled": False,
        "mode": "equity",                  # equity | floating
        "value": 0.0,
        "fired_at": None,
    },
    # mirror the track-only account (accounts.json id) onto this one; off until switched on
    "copy": {"enabled": False, "source_id": "2", "max_lots": 2.0, "dry_run": True},
    "autoclose": {
        "enabled": False,                  # explicit opt-in
        "close_all_at_daily_loss": False,
        "include_bots_at_daily_loss": False,  # daily-loss circuit breaker: also flatten
                                              # bot/ignored positions (overrides protection)
        "close_after_max_trades": False,   # once daily trade cap is hit, auto-close any
                                           # NEW position opened after it (hard "stop" switch)
        "close_new_after_daily_loss": False,  # once net daily loss limit is hit, auto-close
                                              # any NEW position opened after it

        # never touch positions from these bots. 563001 (vp-algo) is the one
        # that actually shares this terminal — the rest are Exness-demo bots
        # that should not be on the funded account at all.
        "ignore_magics": [556001, 557001, 558101, 559001, 559002, 560001,
                          561001, 562001, 563001, 564001, 565001, 567001, 568001, 569001],
        "manual_only": True,               # only manage magic==0 (manual) + dashboard trades
    },
}

# 563001 belongs to the vp-algo bot, which trades this same FundingPips
# terminal. Sharing it would make the auto-manager treat that bot's positions
# as dashboard trades and move its stops — and vp-algo's backtest explicitly
# rejects trailing (PF 2.00 without, 1.67-1.88 with).
DASHBOARD_MAGIC = 566001


def connect():
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _conn.executescript(SCHEMA)
        _migrate_margin_obs(_conn)
        # migration: add risk_pips to pre-existing excursions tables
        try:
            _conn.execute("ALTER TABLE excursions ADD COLUMN risk_pips REAL")
        except sqlite3.OperationalError:
            pass  # column already exists
        _conn.commit()
    return _conn


REPLACE_KEYS = {"symbol_rules", "ignore_magics"}  # replace wholesale, never deep-merge


def _merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if k not in REPLACE_KEYS and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def get_settings():
    with _lock:
        cur = connect().execute("SELECT value FROM settings WHERE key='app'")
        row = cur.fetchone()
    stored = json.loads(row[0]) if row else {}
    return _merge(DEFAULT_SETTINGS, stored)


def save_settings(partial):
    merged = _merge(get_settings(), partial)
    with _lock:
        connect().execute(
            "INSERT INTO settings(key,value) VALUES('app',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(merged),))
        connect().commit()
    return merged


def log_event(type_, message, severity="info", symbol=None, details=None):
    with _lock:
        connect().execute(
            "INSERT INTO events(ts,type,severity,symbol,message,details) VALUES(?,?,?,?,?,?)",
            (time.time(), type_, severity, symbol, message,
             json.dumps(details) if details else None))
        connect().commit()


def recent_event_exists(type_, within_sec, symbol=None):
    """Dedup helper — has this event type fired recently?"""
    q = "SELECT 1 FROM events WHERE type=? AND ts>?"
    args = [type_, time.time() - within_sec]
    if symbol is not None:
        q += " AND symbol=?"
        args.append(symbol)
    with _lock:
        return connect().execute(q + " LIMIT 1", args).fetchone() is not None


def get_events(limit=200, type_=None, severity=None):
    q = "SELECT id,ts,type,severity,symbol,message,details FROM events"
    conds, args = [], []
    if type_:
        conds.append("type=?"); args.append(type_)
    if severity:
        conds.append("severity=?"); args.append(severity)
    if conds:
        q += " WHERE " + " AND ".join(conds)
    q += " ORDER BY ts DESC LIMIT ?"
    args.append(limit)
    with _lock:
        rows = connect().execute(q, args).fetchall()
    return [{"id": r[0], "ts": r[1], "type": r[2], "severity": r[3],
             "symbol": r[4], "message": r[5],
             "details": json.loads(r[6]) if r[6] else None} for r in rows]


def set_daily_flag(date_str, **flags):
    with _lock:
        conn = connect()
        conn.execute("INSERT OR IGNORE INTO daily_flags(date) VALUES(?)", (date_str,))
        for k, v in flags.items():
            if k in ("goal_reached", "loss_limit_hit", "violations"):
                conn.execute(f"UPDATE daily_flags SET {k}=? WHERE date=?", (int(v), date_str))
        conn.commit()


def bump_violation(date_str):
    with _lock:
        conn = connect()
        conn.execute("INSERT OR IGNORE INTO daily_flags(date) VALUES(?)", (date_str,))
        conn.execute("UPDATE daily_flags SET violations=violations+1 WHERE date=?", (date_str,))
        conn.commit()


def get_daily_flags(date_strs):
    if not date_strs:
        return {}
    marks = ",".join("?" * len(date_strs))
    with _lock:
        rows = connect().execute(
            f"SELECT date,goal_reached,loss_limit_hit,violations FROM daily_flags WHERE date IN ({marks})",
            list(date_strs)).fetchall()
    return {r[0]: {"goal_reached": bool(r[1]), "loss_limit_hit": bool(r[2]),
                   "violations": r[3]} for r in rows}


def add_snapshot(balance, equity, margin, floating, open_trades):
    with _lock:
        conn = connect()
        conn.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?,?,?)",
                     (time.time(), balance, equity, margin, floating, open_trades))
        # keep ~48h at 1 per 10s
        conn.execute("DELETE FROM snapshots WHERE ts < ?", (time.time() - 48 * 3600,))
        conn.commit()


def get_snapshots(hours=24):
    with _lock:
        rows = connect().execute(
            "SELECT ts,balance,equity,floating FROM snapshots WHERE ts>? ORDER BY ts",
            (time.time() - hours * 3600,)).fetchall()
    return [{"ts": r[0], "balance": r[1], "equity": r[2], "floating": r[3]} for r in rows]


def store_trade_snapshot(deal):
    with _lock:
        connect().execute(
            "INSERT OR IGNORE INTO trade_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (deal["ticket"], deal["ts"], deal["symbol"], deal["side"], deal["volume"],
             deal["price"], deal["pnl"], deal["commission"], deal["swap"],
             deal["magic"], deal["comment"]))
        connect().commit()


def get_excursion(deal_ticket):
    with _lock:
        row = connect().execute(
            "SELECT mfe_pips, mae_pips, risk_pips FROM excursions WHERE deal_ticket=?",
            (deal_ticket,)).fetchone()
    return {"mfe_pips": row[0], "mae_pips": row[1], "risk_pips": row[2]} if row else None


# ---------------- kill switch ----------------


def _migrate_margin_obs(conn):
    """Older DBs have margin_observations without account_leverage. Rows from
    then were taken under an unknown leverage, so they stay NULL and are
    ignored rather than silently applied at the wrong one."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(margin_observations)")]
    if cols and "account_leverage" not in cols:
        conn.execute("ALTER TABLE margin_observations ADD COLUMN account_leverage REAL")
        conn.commit()


def record_margin_observation(login, symbol, notional, margin, quoted_margin,
                              account_leverage=None):
    """Ground truth for what the broker really charges on ONE instrument.

    `order_calc_margin` asks the terminal, and the terminal is usually right —
    but it answers using the leverage the terminal currently believes it has.
    When the account leverage is changed broker-side the two can disagree until
    the terminal catches up, and the only unarguable reading is the margin an
    OPEN position actually consumed. Record it whenever it can be attributed
    cleanly (a single-symbol book).

    The reading is stamped with the account leverage it was taken under,
    because it is only meaningful at that leverage: an observation made at
    1:100 says nothing about the same symbol at 1:2000.
    """
    if not margin or margin <= 0 or not notional:
        return
    with _lock:
        connect().execute(
            "INSERT INTO margin_observations(key,login,symbol,observed_leverage,"
            "quoted_leverage,factor,notional,margin,account_leverage,observed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "observed_leverage=excluded.observed_leverage, "
            "quoted_leverage=excluded.quoted_leverage, factor=excluded.factor, "
            "notional=excluded.notional, margin=excluded.margin, "
            "account_leverage=excluded.account_leverage, "
            "observed_at=excluded.observed_at",
            (f"{login}:{symbol}", str(login), symbol,
             round(notional / margin, 2),
             round(notional / quoted_margin, 2) if quoted_margin else None,
             round(margin / quoted_margin, 3) if quoted_margin else None,
             round(notional, 2), round(margin, 2),
             float(account_leverage) if account_leverage else None, time.time()))
        connect().commit()


def get_margin_observations(login=None, account_leverage=None):
    """Observations for this login. Pass `account_leverage` to get only the
    readings still valid at the CURRENT leverage — a change broker-side
    invalidates every earlier reading, and rows recorded before this column
    existed have a NULL leverage and are excluded by the same comparison."""
    q = ("SELECT symbol,observed_leverage,quoted_leverage,factor,margin,"
         "account_leverage,observed_at FROM margin_observations")
    where, args = [], []
    if login is not None:
        where.append("login=?"); args.append(str(login))
    if account_leverage is not None:
        where.append("account_leverage=?"); args.append(float(account_leverage))
    if where:
        q += " WHERE " + " AND ".join(where)
    with _lock:
        rows = connect().execute(q, args).fetchall()
    return {r[0]: {"observed_leverage": r[1], "quoted_leverage": r[2],
                   "factor": r[3], "margin": r[4], "account_leverage": r[5],
                   "observed_at": r[6]} for r in rows}


def get_killswitch():
    with _lock:
        row = connect().execute(
            "SELECT until, armed_at, reason, flatten_on_arm, close_new "
            "FROM killswitch WHERE id=1").fetchone()
    if not row:
        return None
    return {"until": row[0], "armed_at": row[1], "reason": row[2],
            "flatten_on_arm": row[3], "close_new": row[4]}


def set_killswitch(until, armed_at, reason, flatten_on_arm, close_new):
    with _lock:
        connect().execute(
            "INSERT INTO killswitch(id,until,armed_at,reason,flatten_on_arm,close_new) "
            "VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "until=excluded.until, armed_at=excluded.armed_at, "
            "reason=excluded.reason, flatten_on_arm=excluded.flatten_on_arm, "
            "close_new=excluded.close_new",
            (until, armed_at, reason, flatten_on_arm, close_new))
        connect().commit()


def clear_killswitch():
    with _lock:
        connect().execute("DELETE FROM killswitch WHERE id=1")
        connect().commit()


# ---------------- platform-day baseline (UTC+3) ----------------

def _day_key(date_str, login):
    """Baselines are per ACCOUNT per day.

    The terminal can be switched between accounts at any time. Keyed on date
    alone, a $50,000 funded account's opening balance gets applied to whatever
    account is connected next — which reads as an instant daily-loss breach on
    a smaller account, and could hide a real one on a bigger account.
    """
    return f"{login or 0}:{date_str}"


def get_prop_day(date_str, login=None):
    with _lock:
        row = connect().execute(
            "SELECT date, open_balance, open_equity, recorded_at "
            "FROM prop_days WHERE date=?", (_day_key(date_str, login),)).fetchone()
    if not row:
        return None
    return {"date": date_str, "open_balance": row[1], "open_equity": row[2],
            "recorded_at": row[3]}


def set_prop_day(date_str, open_balance, open_equity, login=None):
    """First observation of a platform day wins — later ticks must not overwrite
    the opening snapshot with mid-day values."""
    with _lock:
        connect().execute(
            "INSERT OR IGNORE INTO prop_days(date,open_balance,open_equity,recorded_at) "
            "VALUES(?,?,?,?)",
            (_day_key(date_str, login), open_balance, open_equity, time.time()))
        connect().commit()


def save_excursion(deal_ticket, mfe_pips, mae_pips, risk_pips=None):
    with _lock:
        connect().execute(
            "INSERT OR REPLACE INTO excursions(deal_ticket,mfe_pips,mae_pips,risk_pips) "
            "VALUES(?,?,?,?)",
            (deal_ticket, mfe_pips, mae_pips, risk_pips))
        connect().commit()


# ---- your own setup tags on closed trades (MT5 has no field for it) ----
def get_trade_tags():
    with _lock:
        return {r[0]: r[1] for r in connect().execute("SELECT position_id, tag FROM trade_tags")}


def set_trade_tag(position_id, tag):
    tag = (tag or "").strip()[:40]
    with _lock:
        if tag:
            connect().execute("INSERT OR REPLACE INTO trade_tags(position_id, tag, ts) VALUES(?,?,?)",
                              (int(position_id), tag, time.time()))
        else:
            connect().execute("DELETE FROM trade_tags WHERE position_id=?", (int(position_id),))
        connect().commit()
