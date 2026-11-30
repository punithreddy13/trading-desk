"""Trading calculators: lot size, currency, position size, margin, P/L, swap.

Every money figure comes from the connected terminal — `order_calc_profit` for
P&L and `order_calc_margin` for margin — not from the textbook
`pips x pip_value x lots` formula. On this account that distinction is not
academic: FundingPips-SIM1 reports XAUUSD `trade_tick_value` as 0.01 when the
real figure is 1.00, so a formula-based calculator would size gold positions
100x too large. Asking the server the same question it will answer at fill time
is the only way to be sure.
"""
from . import mt5_client as mt5c

SWAP_MODES = {
    0: "disabled", 1: "points", 2: "money (base currency)",
    3: "interest current", 4: "interest open", 5: "reopen current",
    6: "reopen bid", 7: "money (margin currency)",
}


def _need(symbol):
    info = mt5c.symbol_info(symbol)
    if info is None:
        raise ValueError(f"unknown symbol {symbol}")
    if info["bid"] is None or info["ask"] is None:
        raise ValueError(f"no live price for {symbol} — is the market open?")
    return info


def _money_per_lot(symbol, side, distance, entry=None):
    """What `distance` of price movement is worth, per 1.00 lot, in account
    currency. Signed positive. None if the server will not quote it."""
    info = _need(symbol)
    entry = entry if entry is not None else (info["ask"] if side == "buy" else info["bid"])
    exit_px = entry - distance if side == "buy" else entry + distance
    v = mt5c.calc_profit(symbol, side, 1.0, entry, exit_px)
    return abs(v) if v is not None else None


def pip_value(symbol, lots=1.0):
    """Account-currency value of one pip at `lots`, straight from the server."""
    info = _need(symbol)
    pip = info["pip_size"]
    if not pip:
        return None
    per_lot = _money_per_lot(symbol, "buy", pip)
    if per_lot is None:
        return None
    return {
        "pip_size": pip,
        "per_lot": round(per_lot, 4),
        "at_lots": round(per_lot * lots, 4),
        "lots": lots,
    }


# ---------------------------------------------------------------- lot size

def lot_size(symbol, balance, risk_pct, sl_pips=None, risk_money=None,
             sl_price=None, entry=None, pip_size=None, side="buy"):
    """Largest position whose stop-out costs no more than the risk budget.

    The stop can be given as a pip distance OR as an actual stop price — most
    people know where their stop sits, not how many pips away it is, and
    typing a price into a pips box silently produces a wildly wrong size.

    Rounds DOWN to the broker's lot step; rounding up would quietly exceed the
    risk the user just typed.
    """
    info = _need(symbol)
    pip = float(pip_size) if pip_size else info["pip_size"]
    if not pip:
        raise ValueError(f"cannot determine pip size for {symbol}")

    ref = float(entry) if entry else (info["ask"] if side == "buy" else info["bid"])
    warnings = []
    suggest = None

    if sl_price:
        distance = abs(ref - float(sl_price))
        if distance <= 0:
            raise ValueError(
                f"stop price {sl_price} is the same as the entry {ref}")
        sl_pips = distance / pip
    else:
        if not sl_pips or sl_pips <= 0:
            raise ValueError("give a stop distance in pips, or a stop price")
        distance = pip * float(sl_pips)
        # Typing a PRICE into the pips box is the classic error, and it returns
        # a confidently wrong size rather than an error. Two independent smells:
        # the number sits right on top of the current price, or the implied
        # move is a large fraction of the instrument's value.
        if abs(float(sl_pips) - ref) < ref * 0.05:
            warnings.append(
                f"{sl_pips:,.3f} is almost exactly the current price "
                f"({ref:,.2f}). As a pip distance it means a {distance:,.2f} "
                f"move, which is probably not what you meant.")
            # machine-readable so the UI can offer a one-click fix rather than
            # asking the user to change a dropdown, retype, and recalculate
            suggest = {"mode": "sl_price", "value": float(sl_pips),
                       "label": f"Use {sl_pips:,.3f} as my stop price instead"}
        elif distance > ref * 0.3:
            warnings.append(
                f"A {sl_pips:,.0f}-pip stop is a {distance:,.2f} move on an "
                f"instrument trading at {ref:,.2f}. Check the units.")

    budget = float(risk_money) if risk_money is not None else balance * risk_pct / 100.0
    if budget <= 0:
        raise ValueError("risk budget must be greater than zero")

    per_lot = _money_per_lot(symbol, side, distance, entry=ref)
    if not per_lot:
        raise ValueError(f"broker will not quote a P&L for {symbol}")

    raw = budget / per_lot
    step = info["volume_step"] or 0.01
    lots = int(raw / step) * step
    lots = round(lots, 8)

    if lots < info["volume_min"]:
        warnings.append(
            f"{lots:g} lots is below the {info['volume_min']:g} minimum for "
            f"{symbol}. The smallest tradable position risks "
            f"{per_lot * info['volume_min']:,.2f} — more than your "
            f"{budget:,.2f} budget.")
    if info["volume_max"] and lots > info["volume_max"]:
        warnings.append(f"capped at the {info['volume_max']:g} lot broker maximum")
        lots = info["volume_max"]

    actual = per_lot * lots
    margin = mt5c.calc_margin(symbol, side, lots, ref) if lots > 0 else 0.0
    return {
        "symbol": symbol, "lots": lots, "raw_lots": round(raw, 4),
        "risk_budget": round(budget, 2),
        "actual_risk": round(actual, 2),
        "risk_pct_of_balance": round(actual / balance * 100, 3) if balance else None,
        "sl_pips": round(sl_pips, 2), "pip_size": pip,
        "sl_distance": round(distance, info["digits"]),
        "sl_price": round(sl_price, info["digits"]) if sl_price else None,
        "entry": ref,
        "pip_value_per_lot": round(per_lot / sl_pips, 4) if sl_pips else None,
        "loss_per_lot_at_sl": round(per_lot, 2),
        "margin_required": round(margin, 2) if margin else None,
        "volume_min": info["volume_min"], "volume_step": step,
        "price": info["ask"], "warnings": warnings, "suggest": suggest,
        "below_minimum": lots < info["volume_min"],
        "min_lot_risk": round(per_lot * info["volume_min"], 2),
    }


# ---------------------------------------------------------------- position size

def position_size(symbol, lots):
    """Notional exposure and per-pip value of a given lot size."""
    info = _need(symbol)
    units = lots * info["contract_size"]
    notional = units * info["ask"]
    pv = pip_value(symbol, lots)
    margin = mt5c.calc_margin(symbol, "buy", lots, info["ask"])
    return {
        "symbol": symbol, "lots": lots,
        "contract_size": info["contract_size"],
        "units": round(units, 4),
        "notional_quote": round(notional, 2),
        "quote_currency": info["currency_profit"],
        "base_currency": info["currency_base"],
        "price": info["ask"],
        "pip_value": pv,
        "margin_required": round(margin, 2) if margin else None,
        "leverage_used": round(notional / margin, 1) if margin else None,
    }


# ---------------------------------------------------------------- margin

def margin(symbol, lots, side="buy", price=None):
    info = _need(symbol)
    px = price or (info["ask"] if side == "buy" else info["bid"])
    m = mt5c.calc_margin(symbol, side, lots, px)
    if m is None:
        raise ValueError(f"broker will not quote margin for {symbol}")
    acct = mt5c.account()
    notional = lots * info["contract_size"] * px
    return {
        "symbol": symbol, "lots": lots, "side": side, "price": px,
        "margin": round(m, 2),
        "margin_currency": info["currency_margin"],
        "notional": round(notional, 2),
        "effective_leverage": round(notional / m, 1) if m else None,
        "account_leverage": acct["leverage"] if acct else None,
        "free_margin": acct["free_margin"] if acct else None,
        "free_margin_after": round(acct["free_margin"] - m, 2) if acct else None,
        "affordable": bool(acct and m <= acct["free_margin"]),
    }


# ---------------------------------------------------------------- profit / loss

def profit_loss(symbol, side, lots, entry, exit_price):
    info = _need(symbol)
    v = mt5c.calc_profit(symbol, side, lots, entry, exit_price)
    if v is None:
        raise ValueError(f"broker will not quote a P&L for {symbol}")
    pip = info["pip_size"] or info["point"]
    move = (exit_price - entry) if side == "buy" else (entry - exit_price)
    acct = mt5c.account()
    return {
        "symbol": symbol, "side": side, "lots": lots,
        "entry": entry, "exit": exit_price,
        "profit": round(v, 2),
        "currency": acct["currency"] if acct else "",
        "price_move": round(move, info["digits"]),
        "pips": round(move / pip, 1) if pip else None,
        "pip_size": pip,
        "per_pip": round(v / (move / pip), 4) if pip and move else None,
        "pct_of_balance": round(v / acct["balance"] * 100, 3)
                          if acct and acct["balance"] else None,
    }


# ---------------------------------------------------------------- swap

def swap(symbol, lots, side="buy", nights=1):
    """Overnight financing. MT5 quotes swap per lot per night, but the UNIT
    depends on swap_mode — points, account money, or margin currency — so the
    mode is reported alongside rather than silently assumed."""
    info = _need(symbol)
    raw = info["swap_long"] if side == "buy" else info["swap_short"]
    mode = info["swap_mode"]
    per_night = None
    if mode == 1:                       # points
        per_lot_point = _money_per_lot(symbol, side, info["point"])
        if per_lot_point is not None:
            per_night = raw * per_lot_point * lots
    elif mode in (2, 7):                # already money
        per_night = raw * lots
    return {
        "symbol": symbol, "side": side, "lots": lots, "nights": nights,
        "swap_rate": raw,
        "swap_mode": mode,
        "swap_mode_label": SWAP_MODES.get(mode, str(mode)),
        "per_night": round(per_night, 4) if per_night is not None else None,
        "total": round(per_night * nights, 2) if per_night is not None else None,
        "triple_day": info["swap_rollover3days"],
        "triple_day_label": ["Sunday", "Monday", "Tuesday", "Wednesday",
                             "Thursday", "Friday", "Saturday"][
                                info["swap_rollover3days"]]
                            if 0 <= info["swap_rollover3days"] <= 6 else None,
        "note": (None if per_night is not None else
                 f"This symbol charges swap as '{SWAP_MODES.get(mode, mode)}', "
                 "which cannot be converted to money without the broker's own "
                 "rate. The raw figure is shown as-is."),
    }


# ---------------------------------------------------------------- currency

def convert(amount, from_ccy, to_ccy):
    """Convert between currencies using the terminal's own quotes.

    Tries FROMTO, then TOFROM inverted, then triangulates through USD — a
    broker rarely carries every cross directly.
    """
    from_ccy, to_ccy = from_ccy.upper(), to_ccy.upper()
    if from_ccy == to_ccy:
        return {"amount": amount, "from": from_ccy, "to": to_ccy,
                "rate": 1.0, "result": round(amount, 2), "via": "same currency"}

    rate, via = _rate(from_ccy, to_ccy)
    if rate is None:
        raise ValueError(
            f"no path from {from_ccy} to {to_ccy} on this broker's symbol list")
    return {"amount": amount, "from": from_ccy, "to": to_ccy,
            "rate": round(rate, 6), "result": round(amount * rate, 2), "via": via}


def _direct(a, b):
    """Mid price of pair AB if the broker lists it, else None."""
    for name in mt5c.resolve_pair(a, b):
        info = mt5c.symbol_info(name)
        if info and info["bid"] and info["ask"]:
            return (info["bid"] + info["ask"]) / 2.0, name
    return None, None


def _rate(a, b):
    r, name = _direct(a, b)
    if r:
        return r, f"{name} direct"
    r, name = _direct(b, a)
    if r:
        return 1.0 / r, f"{name} inverted"
    # triangulate through USD
    if "USD" not in (a, b):
        ra, na = _rate_to_usd(a)
        rb, nb = _rate_to_usd(b)
        if ra and rb:
            return ra / rb, f"via USD ({na}, {nb})"
    return None, None


def _rate_to_usd(ccy):
    if ccy == "USD":
        return 1.0, "USD"
    r, name = _direct(ccy, "USD")
    if r:
        return r, name
    r, name = _direct("USD", ccy)
    if r:
        return 1.0 / r, f"{name} inverted"
    return None, None

# ---------------------------------------------------------------- leverage scan

def _notional_account_ccy(info, lots, acct_ccy):
    """Position value in the ACCOUNT's currency.

    Notional = contract_size * price, which is the value in the QUOTE currency,
    then converted quote -> account. This is the one definition that holds for
    every instrument type:

      EURUSD  100,000 * 1.168        = $116,800   (quote already USD)
      USDJPY  100,000 * 158.88 JPY   -> /158.88   = $100,000
      XAUUSD  100oz   * 4,576        = $457,600
      NAS100  1       * 24,000       = $24,000

    Valuing by the BASE currency instead breaks index CFDs, whose currency_base
    is set to the account currency with a contract size of 1 — that reports a
    $24,000 NAS100 lot as $1 and an effective leverage of 0:1.
    """
    px = info["ask"] or info["bid"]
    if not px:
        return None
    value_in_quote = lots * info["contract_size"] * px
    quote = info["currency_profit"]
    if quote == acct_ccy:
        return value_in_quote
    rate, _ = _rate(quote, acct_ccy)
    if rate:
        return value_in_quote * rate
    return None


def _pick_variant(candidates):
    """Prefer the plainest symbol name — XAUUSD over XAUUSD.crp.

    Decorated variants (.crp, .r, micro) are often non-tradable or carry
    placeholder specs; XAUUSD.crp quotes a margin of $0.05 on a 100oz lot,
    which renders as 9,000,000:1 leverage and drowns the real rows.
    """
    return sorted(candidates, key=lambda n: (len(n), n))[0]


def leverage_scan(symbols=None, limit=40):
    """Margin cost and EFFECTIVE leverage per symbol, worst (most expensive) first.

    The account's advertised leverage is a ceiling, not a promise — brokers set
    margin per instrument, and they also change the account leverage itself.
    Gold on one of these accounts margins at 5:1 while the account says 1:50,
    which caps a $5k account at about 0.04 lots. That is the kind of thing you
    want to know before sizing, not after a rejection.

    Rows are tagged `margin_source`: "observed" means a position in that
    symbol has really been held at the current account leverage and this is
    what it cost; "quoted" means the terminal's own figure, which is
    normally right but has not been checked against a fill.
    """
    acct = mt5c.account()
    if acct is None:
        raise ValueError("MT5 not connected")
    acct_ccy = acct["currency"]
    free = acct["free_margin"]

    allnames = mt5c.all_symbol_names()
    if symbols == "gold":
        # every gold variant this broker lists — they do NOT all margin alike
        names = [n for n in allnames if n.upper().startswith("XAU")]
    elif symbols:
        names = [s.strip() for s in symbols if s and s.strip()]
    else:
        prefixes = ("XAUUSD", "XAGUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD",
                    "USDCAD", "USDCHF", "NZDUSD", "BTCUSD", "ETHUSD", "US30",
                    "NAS100", "SPX500", "USOIL", "UK100", "GER40", "JP225")
        names = []
        for p in prefixes:
            hits = [n for n in allnames if n.upper().startswith(p)]
            if hits:
                names.append(_pick_variant(hits))

    try:
        from . import database as _db
        observed = _db.get_margin_observations(acct.get("login"),
                                               acct.get("leverage"))
    except Exception:
        observed = {}

    rows, skipped = [], []
    for name in names[:limit]:
        info = mt5c.symbol_info(name)
        if not info or not info["ask"]:
            skipped.append({"symbol": name, "why": "no price"})
            continue
        margin = mt5c.calc_margin(name, "buy", 1.0, info["ask"])
        if not margin or margin <= 0:
            skipped.append({"symbol": name, "why": "broker quotes no margin"})
            continue
        notional = _notional_account_ccy(info, 1.0, acct_ccy)
        if not notional:
            skipped.append({"symbol": name, "why": f"cannot value in {acct_ccy}"})
            continue
        # order_calc_margin is normally right, but it answers from the
        # leverage the terminal thinks it has. If this symbol has actually
        # been held at the CURRENT leverage, prefer what it really cost.
        obs = observed.get(name)
        source = "quoted"
        if obs and obs.get("factor"):
            margin = margin * obs["factor"]
            source = "observed"
        lev = notional / margin
        # a margin of ~0 on a real contract means placeholder specs, not
        # infinite leverage — report it as unusable rather than as a bargain
        if lev > acct["leverage"] * 20:
            skipped.append({"symbol": name,
                            "why": f"implausible specs (margin {margin} on a "
                                   f"{notional:,.0f} contract)"})
            continue
        # a lot cheaper than the account leverage means broker-imposed margin
        capped = lev < acct["leverage"] * 0.9
        rows.append({
            "symbol": name,
            "margin_source": source,
            "observed_at": (obs or {}).get("observed_at"),
            "contract_size": info["contract_size"],
            "base": info["currency_base"], "quote": info["currency_profit"],
            "price": info["ask"],
            "notional_per_lot": round(notional, 2),
            "margin_per_lot": round(margin, 2),
            "leverage": round(lev, 1),
            "margin_pct": round(margin / notional * 100, 3),
            "capped": capped,
            "max_lots_free_margin": round(free / margin, 2) if margin else None,
            "min_lot_margin": round(margin * info["volume_min"], 2),
            "affordable_min_lot": bool(margin * info["volume_min"] <= free),
        })
    rows.sort(key=lambda r: r["leverage"])       # lowest leverage = priciest
    return {
        "account_leverage": acct["leverage"],
        "account_currency": acct_ccy,
        "free_margin": round(free, 2),
        "equity": round(acct["equity"], 2),
        "rows": rows, "skipped": skipped,
        "observed_symbols": sorted(observed),
        "note": ("Margin marked 'quoted' comes from order_calc_margin, which "
                 "this broker reports up to 20x too low on some symbols. Open a "
                 "position in a symbol once and the real figure is recorded and "
                 "used from then on."),
    }


def exposure(positions, acct):
    """Live margin usage and the leverage you are ACTUALLY running.

    Account leverage is the ceiling the broker allows. Effective leverage is
    what the open book is using right now — total position value divided by
    equity. They are different numbers and the second one is the one that
    hurts: 1:2000 available means nothing if the book is flat, and running
    50:1 on a 1:2000 account is still 50:1 of real exposure.
    """
    if not acct:
        return None
    equity = float(acct.get("equity") or 0)
    notional = 0.0
    rows = []
    for p in positions or []:
        info = mt5c.symbol_info(p["symbol"])
        if not info:
            continue
        v = _notional_account_ccy(info, p["volume"], acct.get("currency", "USD"))
        if v is None:
            continue
        notional += v
        rows.append({"symbol": p["symbol"], "volume": p["volume"],
                     "notional": round(v, 2)})
    used = float(acct.get("margin") or 0)
    free = float(acct.get("free_margin") or 0)
    # What the BROKER is actually charging on the open book. This is the number
    # the order ticket shows: notional / margin. It is per-instrument and is
    # usually far below the account-wide ceiling — 3 oz of XAUUSD247 needs
    # $137.63 on a $13,764 position, i.e. 100:1, on an account advertised
    # at 1:2000. Reporting the ceiling next to it just confuses the two.
    broker_lev = round(notional / used, 1) if used > 0 else None

    # Record ground truth when the book is a SINGLE symbol — only then can the
    # account's total margin be attributed to one instrument.
    syms = {r["symbol"] for r in rows}
    if used > 0 and len(syms) == 1 and notional > 0:
        sym = next(iter(syms))
        info = mt5c.symbol_info(sym)
        lots = sum(r["volume"] for r in rows)
        quoted = mt5c.calc_margin(sym, "buy", lots, info["ask"]) if info else None
        try:
            from . import database as _db
            _db.record_margin_observation(acct.get("login"), sym, notional,
                                          used, quoted, acct.get("leverage"))
        except Exception:
            pass

    # When flat there is no live margin to divide by. The account ceiling is a
    # poor stand-in — it is what the account MAY use, not what any instrument
    # actually charges — so prefer the last reading taken at this leverage.
    last_obs = None
    if broker_lev is None:
        try:
            from . import database as _db
            obs = _db.get_margin_observations(acct.get("login"),
                                              acct.get("leverage"))
            if obs:
                newest = max(obs.items(), key=lambda kv: kv[1]["observed_at"] or 0)
                last_obs = {"symbol": newest[0],
                            "leverage": newest[1]["observed_leverage"]}
        except Exception:
            pass

    return {
        "broker_leverage": broker_lev,
        "last_observed": last_obs,
        "margin_used": round(used, 2),
        "free_margin": round(free, 2),
        "margin_level": round(float(acct.get("margin_level") or 0), 1),
        "margin_used_pct": round(used / equity * 100, 1) if equity else 0.0,
        "notional": round(notional, 2),
        "account_leverage": acct.get("leverage"),
        "effective_leverage": round(notional / equity, 1) if equity > 0 else 0.0,
        "positions": rows,
    }
