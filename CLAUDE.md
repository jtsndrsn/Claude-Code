# Project notes for Claude

PORR (Pre-Open Range Reversal) MNQ futures strategy: TradingView Pine script plus a Python bot and webhook bridge.

- Live setup (Render URL, settings, env var names, TradingView alert, emails): see `porr_bot/DEPLOYMENT.md`
- Bot usage: `porr_bot/README.md`; research and backtest results: `research/RESULTS.md`
- New strategy work: start from `docs/HANDOFF.md` (data sources and reusable backtest code)
- Strategy: `strategies/porr.pine` (v3.6)
- Tests: `cd porr_bot && python -m unittest`
- Render auto-deploys every merge to `main` (bridge restarts ~1-2 min): merge only outside 08:30-11:00 CT on weekdays.
- Never put secrets in the repo or ask for them in chat; they live in Render environment variables.
- User preference: keep explanations brief.
