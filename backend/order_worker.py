"""Order helper process: sends MT5 orders on behalf of the desk.

Why a separate process: mt5.order_send() blocks until the terminal answers and holds
Python's global lock the whole time. When a broker stops responding (VantageMarkets-Demo,
2026-11-07: "Request timeout" after 3 minutes, again and again) that froze EVERY page of
the desk, not just the order. Here only this helper waits; the desk stops waiting after
MT5_ORDER_TIMEOUT seconds and carries on.

Protocol: one JSON object per line on stdin, one JSON answer per line on stdout.
    {"id": 1, "op": "ping"|"send"|"check", "login": 123, "req": {...}}
It attaches to the SAME terminal as the desk (MT5_TERMINAL_PATH / MT5_PORTABLE from the
inherited environment) and refuses to send if that terminal is on a different login than
the one the desk asked for.
"""
import json
import os
import sys

import MetaTrader5 as mt5


def _attach():
    kw = {"timeout": 8000}
    path = os.environ.get("MT5_TERMINAL_PATH", "").strip()
    if path:
        kw["path"] = path
        if os.environ.get("MT5_PORTABLE", "").strip() in ("1", "true", "yes"):
            kw["portable"] = True
    login = os.environ.get("MT5_LOGIN", "").strip()
    if login:
        kw["login"] = int(login)
        kw["password"] = os.environ.get("MT5_PASSWORD", "")
        kw["server"] = os.environ.get("MT5_SERVER", "")
    return mt5.initialize(**kw) and mt5.account_info() is not None


def _handle(msg, state):
    if not state["up"]:
        state["up"] = _attach()
        if not state["up"]:
            return {"ok": False, "sent": False, "err": f"could not attach to the terminal: {mt5.last_error()}"}
    ai = mt5.account_info()
    if ai is None:
        state["up"] = False
        return {"ok": False, "sent": False, "err": f"terminal not answering: {mt5.last_error()}"}
    want = msg.get("login")
    if want and int(want) != int(ai.login):
        return {"ok": False, "sent": False,
                "err": f"terminal is on account {ai.login}, not {want} — order not sent"}
    op = msg.get("op")
    if op == "ping":
        return {"ok": True, "login": ai.login}
    fn = {"send": mt5.order_send, "check": mt5.order_check}.get(op)
    if fn is None:
        return {"ok": False, "sent": False, "err": f"unknown op {op!r}"}
    r = fn(msg.get("req") or {})
    if r is None:
        state["up"] = False
        return {"ok": False, "sent": op == "send", "err": f"order_{op} returned None: {mt5.last_error()}"}
    d = r._asdict()
    d.pop("request", None)
    return {"ok": True, "res": d}


def main():
    state = {"up": False}
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            out = _handle(msg, state)
        except Exception as e:      # never die on one bad request
            out = {"ok": False, "sent": False, "err": f"{type(e).__name__}: {e}"}
        out["id"] = msg.get("id")
        sys.stdout.write(json.dumps(out, default=str) + "\n")
        sys.stdout.flush()
    try:
        mt5.shutdown()
    except Exception:
        pass


if __name__ == "__main__":
    main()
