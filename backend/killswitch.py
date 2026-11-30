"""24-hour trading lockout.

A kill switch that a bad hour can talk you out of is not a kill switch, so the
state lives in SQLite (survives restarts, browser closes, and killing the
server) and disarming requires typing an exact confirmation phrase, which gets
logged as a violation.

While armed:
  - every order placed through the dashboard is refused
  - optionally, any position opened from the terminal is auto-closed on sight
  - optionally, positions open at arm time are flattened immediately
"""
import time

from . import database as db
from . import stats

DISARM_PHRASE = "I ACCEPT THE RISK"
DEFAULT_HOURS = 24.0


def state():
    row = db.get_killswitch()
    if not row:
        return {"active": False, "until": None, "remaining_sec": 0,
                "reason": None, "armed_at": None, "flatten_on_arm": False,
                "close_new": True, "disarm_phrase": DISARM_PHRASE}
    remaining = row["until"] - time.time()
    return {
        "active": remaining > 0,
        "until": row["until"],
        "remaining_sec": max(0, int(remaining)),
        "reason": row["reason"],
        "armed_at": row["armed_at"],
        "flatten_on_arm": bool(row["flatten_on_arm"]),
        "close_new": bool(row["close_new"]),
        "disarm_phrase": DISARM_PHRASE,
    }


def is_active():
    return state()["active"]


def arm(hours=DEFAULT_HOURS, reason="", flatten_on_arm=False, close_new=True):
    """Start (or extend) the lockout. Never shortens an existing lockout."""
    hours = max(0.25, min(float(hours or DEFAULT_HOURS), 168.0))
    now = time.time()
    until = now + hours * 3600.0
    cur = db.get_killswitch()
    if cur and cur["until"] > until:
        until = cur["until"]   # an active longer lockout wins
    db.set_killswitch(until=until, armed_at=now, reason=reason or "manual",
                      flatten_on_arm=int(bool(flatten_on_arm)),
                      close_new=int(bool(close_new)))
    db.log_event("killswitch_armed",
                 f"KILL SWITCH ARMED for {hours:.1f}h"
                 + (f" — {reason}" if reason else "")
                 + (". Flattening open positions." if flatten_on_arm else ""),
                 severity="danger",
                 details={"until": until, "hours": hours,
                          "flatten_on_arm": flatten_on_arm,
                          "close_new": close_new})
    return state()


def disarm(phrase):
    """Break glass. Requires the exact phrase; logged as a violation."""
    st = state()
    if not st["active"]:
        return {"ok": True, "message": "Kill switch is not active.", "state": st}
    if (phrase or "").strip() != DISARM_PHRASE:
        return {"ok": False,
                "message": f'Wrong phrase. Type exactly: "{DISARM_PHRASE}"',
                "state": st}
    db.clear_killswitch()
    db.log_event("killswitch_disarmed",
                 "KILL SWITCH DISARMED EARLY — the lockout you set for yourself "
                 f"had {st['remaining_sec'] // 60} min left. This is logged.",
                 severity="danger",
                 details={"remaining_sec": st["remaining_sec"],
                          "reason": st["reason"]})
    from datetime import date
    db.bump_violation(stats.server_today().isoformat())
    return {"ok": True, "message": "Kill switch disarmed. This was logged.",
            "state": state()}


def auto_arm(hours, reason):
    """Armed by a rule, not by the user. Idempotent — won't re-log every tick."""
    if is_active():
        return None
    return arm(hours=hours, reason=reason, flatten_on_arm=False, close_new=True)
