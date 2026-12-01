# Trading Desk — real-time risk & trade-management dashboard for MetaTrader 5

A self-hosted trading desk that sits between a trader and their MT5 terminal and enforces the
rules a trader sets for themselves: pre-trade risk checks, daily loss limits, a 24-hour kill
switch that can't be talked out of, and automated trade management measured in R multiples.

**Works with any MetaTrader 5 trading account:** any broker, demo or live, standard or cent.
Broker symbol suffixes and contract specs are detected automatically, and several accounts can
run side by side.

- **Stack:** Python · FastAPI · WebSockets · SQLite · MetaTrader 5 API · vanilla JS (ES modules, canvas charts) · Cloudflare Tunnel · Discord/Slack webhooks
- **Size:** ~21k lines · 32 backend modules · 22 frontend views · 70+ REST endpoints

---

## Why it exists

Broker platforms let you place any trade at any time. Most account blow-ups are not strategy
failures but *discipline* failures: revenge trades, oversizing after a loss, trading past a daily
limit. This desk makes those rules mechanical — every order goes through a risk engine, and
trades opened directly in the terminal (bypassing the dashboard) are detected and logged as
violations.

## Architecture

```
 MT5 terminal ──(MetaTrader5 API, pinned terminal path)──┐
                                                         ▼
   ┌─────────────── monitor thread (polls every tick) ────────────────┐
   │  positions · deals · equity  →  risk engine  →  manager / killswitch │
   └───────────────┬──────────────────────────────┬────────────────────┘
                   │ latest snapshot               │ orders (isolated worker process)
                   ▼                               ▼
          FastAPI (REST + WebSocket)        order_worker ──> MT5
                   │
      ┌────────────┼──────────────┬───────────────────┐
      ▼            ▼              ▼                   ▼
  Browser UI   SQLite (journal,   News / calendar     Webhooks + tunnel
  (22 views)   tags, violations)  ingestion + bias    (Discord / Slack)
```

Design decisions worth calling out:

- **Blocking broker calls stay off the event loop.** MT5 calls run in a monitor thread and an
  isolated order worker, so an unresponsive broker can't freeze the API or the WebSocket feed.
- **Fail-safe by default.** Live trading is opt-in (`ALLOW_LIVE_TRADING=false`); on a real account
  the desk can warn but not act until explicitly enabled. Monitor-only mode is available per desk.
- **State that survives restarts.** The kill switch lives in SQLite, so closing the browser or
  killing the server doesn't disarm it; disarming requires typing an exact phrase and is logged.
- **Never act on a bad read.** The copy trader only closes a mirrored trade after a *successful*
  read that no longer lists the source ticket; empty or failed reads are ignored.
- **Broker-agnostic symbols.** Resolves broker suffixes (`XAUUSD`, `XAUUSD+`, `XAUUSDz`…) and
  sizes positions via the broker's own profit calculation instead of trusting `tick_value`,
  which some servers report off by 100x.

## Live data pipeline

Everything on screen is live. The desk merges a broker feed and 30+ public sources into one
stream, with no paid data vendor.

| Source | What's ingested | Refresh |
|---|---|---|
| **MetaTrader 5** | Positions, orders, deal history, equity, M1 candles, ticks | Monitor loop and WebSocket push every 1.5 s; deal history and equity snapshots every 10 s |
| **Headline wire** | 25 RSS/news feeds: CNBC, MarketWatch, BBC, Al Jazeera, DW, ForexLive, FXStreet, OilPrice, CoinDesk, and official releases from the Fed, ECB, Bank of England, White House and Federal Register | Each feed every 90 s, fetched in parallel on an 8-worker thread pool |
| **Economic calendar** | ForexFactory schedule plus TradingView calendar actuals vs forecasts | Calendar every 15 min; actuals every 60 s, **every 15 s around a release** |
| **US Treasury** | Daily par yield curve and auction calendar | 15–30 min TTL cache |
| **Intermarket** | DXY (rebuilt from 5 broker FX pairs with the ICE index weights when the broker has no DXY), oil, gold, indices | 2–5 s TTL |

How it stays reliable:

- **Adaptive polling:** the calendar poll speeds up near scheduled releases; the rate-limited
  FinancialJuice wire backs off exponentially on HTTP 429 (60 s → 600 s ceiling) and recovers on success.
- **Deduplication:** each item gets a stable SHA-1 ID, and the same headline syndicated across
  outlets within 12 h (matched on the normalized title) is shown once.
- **Per-source TTL caches** so the UI can refresh aggressively without hammering upstream sites,
  and so one slow or failing feed never blocks the others.
- **Push, not pull:** the backend broadcasts a single overview payload over WebSockets, so every
  open browser tab sees the same state with no polling from the client.
- **Derived signals:** headlines are scored against rule-based themes (rates, war/escalation,
  tariffs, AI-regulation…) into a gold and Nasdaq bias, then checked against the actual price
  move; high-impact items fire dashboard banners and optional Discord/Slack alerts.

## Features

| Area | What it does |
|---|---|
| **Risk engine** | Pre-trade validation returning `pass / warn / block` per rule: max risk per trade, daily loss limit, max trades, mandatory stop loss, revenge-trade cooldown, overtrading warnings |
| **Kill switch** | 24h lockout: refuses dashboard orders, optionally auto-closes terminal-opened positions and flattens existing ones |
| **Trade manager** | Rules in R multiples: partial take-profits (1:1, 1:2, 1:3), break-even, trailing stop, floating-P&L cash-out |
| **Execution** | Lot-size / margin / P&L / swap calculators, one-click execute with risk preview, partial close, stop moves |
| **Copy trader** | Mirrors a track-only account onto the desk's account with the same risk guards; no chasing of pre-existing positions |
| **Analytics** | Equity & balance curves, P&L calendar, per-symbol breakdowns, MAE/MFE excursion analysis, discipline score, trade journal with tags |
| **Macro & news** | Economic calendar with actual-vs-forecast surprise and price-move study, headline feed with rule-based gold/Nasdaq bias, US Treasury yield curve & auction calendar, synthetic DXY from FX crosses |
| **Strategy bots** | EMA 9/15 pullback and Power-of-Three signal bots, ported 1:1 from their backtests — each ships with its research status, including the ones that failed null tests |
| **Remote access** | Optional Cloudflare tunnel with password login, signed expiring HttpOnly cookies and an audit trail of logins |
| **Multi-account** | Connect any number of MT5 accounts from any broker: one desk per terminal, each on its own port and data directory; add accounts from the UI without the desk ever seeing the account password |

## Running it

Requires Windows (the MetaTrader 5 Python package is Windows-only), Python 3.11+, and an MT5
terminal logged in to an account — **use a demo account**.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env          # then set MT5_TERMINAL_PATH
copy accounts.example.json accounts.json
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8813
```

Open http://127.0.0.1:8813.

## Disclaimer

Educational / personal tooling. Not financial advice. Trading leveraged products carries a high
risk of loss — run this against a demo account.
