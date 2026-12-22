# PORR live setup (reference)

Secrets (API keys, passphrase, Gmail App Password) are stored ONLY in Render's environment variables,
never in this repo or in chat.

## Overview
TradingView (PORR v3.8 strategy alerts) -> webhook -> bridge on Render -> Webull PAPER account (MNQ futures).
No PC or Claude session needs to be running.

## Render (bridge host)
- URL / webhook: https://claude-code-pl6a.onrender.com/   (GET shows {"ok": true, "position": ..., "working": [...]})
- Status page: https://claude-code-pl6a.onrender.com/status?key=<STATUS_KEY> (position, orders, today's trades and P&L,
  activity; refreshes every 15 s). Optional env STATUS_KEY protects it; without it the page is public (read-only).
- Service type: Web Service, plan Starter ($7/mo, 0.5 CPU / 512 MB), region Ohio
- Repo `jtsndrsn/Claude-Code`, branch `main`
- Root Directory `porr_bot`; Build `pip install -r requirements.txt`;
  Start `python bridge.py --config config.render.toml`
- Disk: mount `/var/data`, 1 GB (trades.csv + bridge_state.json)
- Health Check Path `/`; Pre-Deploy Command empty
- Auto-Deploy ON ("On Commit", since 2026-11-30): every merge to `main` deploys and restarts the bridge (~1-2 min
  offline; the disk rules out zero-downtime deploys). Merge to `main` only outside 08:30-11:00 CT on weekdays.
- Environment variables:
  - PYTHON_VERSION=3.12.7, DATA_DIR=/var/data, WEBULL_SANDBOX=true
  - WEBULL_PAPER_ACCOUNT_ID = the paper **Futures** account ID (since Nov 2026 it starts `5GJ6L6QG` and ends `VLIR48`;
    the old `ERJU7...` ID is invalid). Webull can change it; to check, in the Render Shell (already in porr_bot):
    `WB_KEY=$WEBULL_PAPER_APP_KEY WB_SECRET=$WEBULL_PAPER_APP_SECRET python wb_check.py`
  - optional STATUS_KEY: protects the /status page (open `/status?key=...`)
  - optional GEX levels (gamma exposure, `gex.py`): GEX_ENABLED=true runs it once each weekday at 07:00 CT (about 2 min per ticker; Webull allows ~35 option requests/min) and
    adds the call wall / put wall / gamma flip (QQQ and NQ prices) to the 08:20 email, the /status page and
    `/var/data/gex_log.csv`. Needs a Webull key with US options market data: check first with wb_check.py
    ("QQQ option contracts / snapshot" lines). Optional: WEBULL_DATA_APP_KEY / WEBULL_DATA_APP_SECRET (if the
    market-data key differs from the trading key), WEBULL_DATA_HOST (default: same host as trading),
    GEX_TICKERS (comma list, default QQQ; QQQ levels are also converted to NQ prices, e.g. QQQ,NVDA,TSLA,AAPL).
    A failure only logs "GEX levels failed" (per ticker) and never affects trading.
    History: one row per ticker per day in `/var/data/gex_log.csv`, and the full per-strike profile (call/put
    GEX and open interest for every strike) in `/var/data/gex/<date>_<TICKER>.json`. Download page:
    `/gex?key=<STATUS_KEY>` (same key as the status page).
    Chart automation: `/levels` (public, no key) serves today's QQQ levels in NQ prices as the GEX Levels data
    block. A Claude scheduled task ("GEX chart update", weekdays 07:20 CT) reads it and rewrites the
    AUTO_DATA line of the user's saved "GEX Levels" TradingView script (Source = Auto) via the TradingView
    connector. Nothing to paste; refresh the chart once. If it fails the chart shows "GEX levels are STALE".
    `/levels` also carries a `hist=` line (each past day's pre-open call wall / flip / put wall in NQ prices,
    from gex_log.csv), drawn faintly on past days by GEX Levels ("Past days" settings).
  - PORR_SYMBOL=MNQH7 (roll each quarter: H/M/U/Z; MNQZ6 expired 2026-12-18 and every place alert then failed with 400 until it was changed), PORR_MAX_CONTRACTS=1
  - secrets: WEBULL_PAPER_APP_KEY, WEBULL_PAPER_APP_SECRET, BRIDGE_PASSPHRASE
  - email: EMAIL_TO, EMAIL_FROM (the user's Gmail), SMTP_PASSWORD (Gmail App Password, 16 letters, no spaces)
    created at https://myaccount.google.com/apppasswords

## VIX-drop days and the gamma flip (v3.8)
- Script input "Gamma-flip rule for breakout days" = Bridge (automatic) (default): on a VIX-drop day the script's
  breakout alerts carry the matching fade order and the 08:30 price. The bridge compares that price with its 07:00
  QQQ gamma flip (in NQ prices): below -> breakouts; at/above -> the fades, with the bridge moving the fade's stop
  to breakeven itself (MNQ price checked every 5 s). No flip that day (GEX job off/failed) -> breakouts.
- The decision is logged on /status ("VIX-drop day: ...") and kept across a restart.
- Needs GEX_ENABLED=true and QQQ in GEX_TICKERS. The chart / Strategy Tester still show breakouts on those days.

## TradingView
- Chart: MNQ, 1-minute timeframe (not 1 second)
- Script: strategies/porr.pine v3.8. Inputs "Webhook bridge": Send order alerts ON, passphrase = BRIDGE_PASSPHRASE
- Properties: On realtime bar tick ON
- One alert: Condition PORR, "alert() function calls only", Webhook URL above, open-ended
- Re-create the alert after any script or input change

## Daily emails (weekdays, CT)
- 08:20 "up and waiting"; 08:40 warning if no alerts since 08:00
- 11:00 flatten; after 11:05 daily P&L (today / week / month)
- 14:50 safety flatten: cancels every open MNQ order on Webull and closes ANY position Webull shows (also manual or leftover ones the bridge never tracked); emails only if it had to close something or could not confirm the account is flat
- Also: "stop re-placed after restart", "UNTRACKED POSITION", "CHECK POSITION"

## Webull
- OpenAPI: paper key works only on sandbox (api.sandbox.webull.com); live market-data needs the
  $228/mo CME OpenAPI subscription (not bought; the bridge does not need it)
- Account allows 1 websocket connection; bridge polls order status every 2.5 s (paper limit 30/min)
- Fees $0.74 per contract per side

## Going live later
Set WEBULL_SANDBOX=false, add WEBULL_APP_KEY / WEBULL_APP_SECRET / WEBULL_ACCOUNT_ID in Render,
start with PORR_MAX_CONTRACTS=1.

## Troubleshooting
- Env var edits only apply with **Save & Deploy**; Manual Deploy alone drops unsaved edits.
- TradingView "webhook failed" + Render log `rejected alert (bad passphrase)` (403): passphrase in Render and in the
  script input differ. Save & Deploy in Render, update the input, then re-create the alert.
- 400 / `ACCOUNT_ACCESS_DENIED` in the Render log: wrong WEBULL_PAPER_ACCOUNT_ID; run wb_check (above) and update it.
- Alerts after 11:00 CT return 200 but are ignored (trade window closed).
- Paper orders and fills do show in the Webull app (paper futures account); the /status page and emails show the bridge's view.
- Contract size: the bridge trades min(alert qty, PORR_MAX_CONTRACTS). Change PORR_MAX_CONTRACTS in Render, then Save & Deploy outside 08:30-11:00 CT.
