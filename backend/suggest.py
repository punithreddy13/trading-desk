"""Auto-fill suggestions for the execution panel.

Given a symbol + side, proposes a complete order: ATR-based stop (1.5×ATR14 on
M5), 1:2 take profit, and lots sized so the SL loss ≈ max_loss_per_trade —
clamped by the absolute lot cap, the per-symbol balance cap, and broker volume
limits. The user still reviews, risk-checks, and clicks execute; this only
fills the form.
"""
import math

from . import mt5_client as mt5c
from .risk import symbol_rule_for


def _atr(bars, period=14):
    """Wilder-style simple ATR over closed bars (drops the forming last bar)."""
    if not bars or len(bars) < period + 2:
        return None
    trs = []
    prev_close = bars[0]["close"]
    for b in bars[1:-1]:
        trs.append(max(b["high"] - b["low"],
                       abs(b["high"] - prev_close),
                       abs(prev_close - b["low"])))
        prev_close = b["close"]
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def _floor_step(x, step):
    if not step or step <= 0:
        return x
    decimals = max(0, -int(math.floor(math.log10(step) + 1e-9)))
    return round(math.floor(x / step + 1e-9) * step, decimals)


def suggest(symbol, side, account, settings):
    info = mt5c.symbol_info(symbol)
    if info is None or info["bid"] is None or info["ask"] is None:
        return {"ok": False, "error": f"no live data for {symbol}"}
    entry = info["ask"] if side == "buy" else info["bid"]
    digits = info["digits"]
    spread = info["spread"] or 0.0

    atr = _atr(mt5c.rates(symbol, "M5", 80) or [])
    atr_basis = "ATR(14, M5)"
    if not atr or atr <= 0:
        # markets just opened / thin symbol: fall back to a spread multiple
        atr = max(spread * 10, info["tick_size"] * 100)
        atr_basis = "spread-based fallback (no candle history)"

    sl_dist = max(1.5 * atr, spread * 3)
    if side == "buy":
        sl = round(entry - sl_dist, digits)
        tp = round(entry + 2 * sl_dist, digits)
    else:
        sl = round(entry + sl_dist, digits)
        tp = round(entry - 2 * sl_dist, digits)

    rules = settings["risk"]
    budget = float(rules.get("max_loss_per_trade") or 0) or 5.0

    caps = [info["volume_max"] or 1e9]
    if float(rules.get("max_lot_size") or 0) > 0:
        caps.append(float(rules["max_lot_size"]))
    balance = account["balance"] if account else 0.0
    _, srule = symbol_rule_for(symbol, rules)
    if srule and balance > 0:
        per100 = float(srule.get("max_lot_per_100_balance") or 0)
        if per100 > 0:
            caps.append(balance / 100.0 * per100)

    lots = info["volume_min"]
    loss_per_lot = None
    if info["tick_size"] > 0 and info["tick_value"] > 0:
        loss_per_lot = sl_dist / info["tick_size"] * info["tick_value"]
        if loss_per_lot > 0:
            lots = budget / loss_per_lot
    lots = max(_floor_step(min([lots] + caps), info["volume_step"]),
               info["volume_min"])

    est_risk = round(loss_per_lot * lots, 2) if loss_per_lot else None
    note = (f"SL = 1.5×{atr_basis}, TP = 2R; lots sized for ≈${budget:.2f} risk"
            + (f" (min lot forces ≈${est_risk:.2f})"
               if est_risk and est_risk > budget * 1.05 else ""))
    return {"ok": True, "symbol": info["symbol"], "side": side,
            "entry": entry, "atr": round(atr, digits), "sl": sl, "tp": tp,
            "lots": lots, "est_risk": est_risk, "risk_budget": budget,
            "note": note}
