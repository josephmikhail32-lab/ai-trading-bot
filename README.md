# AI Trading Bot

Self-improving paper-trading agent for US equities. Multi-tier AI cascade (Cerebras â†’ Gemini â†’ Groq), 5 intraday strategies, regime detection, Monte Carlo edge validation, live Streamlit dashboard, Telegram chat interface.

Built solo by [Joseph Mikhail](https://github.com/josephmikhail32-lab) â€” a 19-year-old general engineering undergrad â€” to learn production AI systems end-to-end.

---

## What it does

The bot runs autonomously during US market hours on an Alpaca paper account. Every 90 seconds it:

1. Pulls real-time bars + indicators (RSI, VWAP, ATR, ADX) for the watchlist
2. Classifies current SPY regime (trending up/down, ranging, volatile)
3. Filters which strategies are appropriate for that regime
4. Detects setups per strategy (ORB breakout, gap fill, VWAP bounce/rejection, RSI mean reversion)
5. Asks the smart-tier LLM to score each setup with confidence + reasoning
6. Enters via Alpaca bracket orders if confidence â‰¥ 0.62 and Kelly-sized R/R is favorable
7. Logs everything to SQLite, posts to Telegram, learns from every closed trade

A research agent runs in parallel every 30 min pulling news (Reuters, WSJ, CNBC, FRED macro, GDELT global), insider trades, earnings calendar, and feeds it all to the LLM for a regime/sentiment summary that biases the watchlist.

## Why this exists

I wanted to learn how production AI systems work in practice â€” not in tutorials. A trading bot has real hooks for the things I cared about:

- **LLM orchestration with fallbacks** â€” Cerebras is fast but its catalog rotates. When it returns 404 or rate-limits, falls through to Gemini, then Groq's 70B, then Groq's 8B. Same prompt, different provider.
- **Multi-source data engineering** â€” Yahoo Finance bars, Alpaca real-time, FRED macro, Finnhub news, GDELT geopolitics, Stocktwits sentiment. Each has its own rate limits, auth model, and failure modes.
- **State management without a database team** â€” 14-table SQLite schema, write-ahead-log mode, hot-reload from disk on crash, reconcile against broker state at startup.
- **Risk + ops** â€” 2% per-position cap, 3% daily loss kill-switch, per-strategy paused-after-losses, real-time halt via Telegram command.

Everything runs on a custom-built dual-GPU AI inference rig at home (specs in `docs/INFRA.md`).

## Architecture

```
                â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
                â”‚  research_agent  â”‚  every 30 min â€” pulls news, macro, GDELT
                â””â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜            updates watchlist
                         â”‚
                         â–¼
â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
â”‚              market_agent (every 90s)          â”‚
â”‚  â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”  â”‚
â”‚  â”‚ 1. detect_regime() â€” trending/ranging/etcâ”‚  â”‚
â”‚  â”‚ 2. filter strategies by regime affinity  â”‚  â”‚
â”‚  â”‚ 3. detect setups per active strategy     â”‚  â”‚
â”‚  â”‚ 4. evaluate_trade_entry() â†’ smart LLM    â”‚â”€â”€â”¼â”€â”€â†’ Cerebras â†’ Gemini â†’ Groq cascade
â”‚  â”‚ 5. bracket order via Alpaca              â”‚  â”‚
â”‚  â”‚ 6. log to state.db + Telegram alert      â”‚  â”‚
â”‚  â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜  â”‚
â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜
                         â”‚
                         â–¼
              â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
              â”‚   trade_outcomes    â”‚  every closed trade â†’ lessons table
              â”‚      (SQLite)       â”‚  drives self-improvement
              â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜
                         â”‚
       â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¼â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
       â–¼                 â–¼                  â–¼
  dashboard.py     monte_carlo.py     telegram_chat.py
  (Streamlit HUD)   (edge validation)  (Telegram bot â€” Joseph can /halt, /close, /pnl)
```

## Strategies

| Strategy | Setup | Side | Regime affinity |
|----------|-------|------|-----------------|
| ORB breakout | Price closes outside opening 30-min range | Long or Short | Trending, Volatile |
| Gap fill | Pre-market gap >1.5%, first bar fades opposite | Long or Short | Trending, Volatile |
| VWAP bounce | Price 0.2-1.2% below VWAP, bullish bar | Long | Trending up, Ranging |
| VWAP rejection | Price 0.2-1.2% above VWAP, bearish bar | Short | Trending down, Ranging |
| RSI mean reversion | RSI < 28 or > 72 on 5-min | Long or Short | Ranging only |

Strategies are gated by current SPY regime â€” mean reversion in a strong trend bleeds money, breakout in a tight range whipsaws.

## Multi-tier AI router

The same `ask_smart()` / `ask_light()` interface cascades through providers transparently:

```python
TIER_SMART = [
    ("cerebras", "zai-glm-4.7"),         # primary â€” Cerebras inference HW
    ("cerebras", "gpt-oss-120b"),        # backup if first 429s
    ("gemini",   "gemini-2.5-flash"),    # if Cerebras unavailable
    ("groq",     "llama-3.3-70b-versatile"),
    ("groq",     "llama-3.1-8b-instant"),
]
```

If any provider returns 429 / 404 / 500, the router moves to the next tier without dropping the request. Same prompt format works across all five backends.

## Self-improvement loop

Every closed trade writes to `trade_outcomes` with the strategy, AI confidence at entry, exit reason, and PnL. A separate `lessons` table is appended whenever a strategy hits a 3-loss streak. Future entry prompts include the last 5 lessons for that strategy, giving the LLM context to avoid repeating mistakes.

A `confidence_calibration` table buckets predicted-confidence vs realized-win-rate so the bot knows when its AI is overconfident (e.g. saying 0.8 but actually winning at 0.6).

## Live dashboard

`tools/dashboard.py` is a Streamlit HUD that shows session P&L, equity curve, win/loss donut, open positions, and last 10 closed trades. Auto-refreshes every 30 seconds.

```bash
streamlit run tools/dashboard.py
```

## Backtester + Monte Carlo

`tools/backtest.py` pulls 12 months of 5-min Alpaca bars and replays every strategy with the regime filter applied. Outputs a CSV.

`tools/monte_carlo.py` resamples closed trades with replacement N times to test if the bot's track record reflects real edge or a lucky sample. Labels each strategy REAL / MARGINAL / FRAGILE based on what % of resampled paths lose money.

## File map

```
agents/
  market_agent.py          # 90s loop â€” runs strategies, calls AI, places brackets
  research_agent.py        # 30 min loop â€” news + macro + GDELT, updates watchlist
  options_agent.py         # options-specific entries (delta + IV-rank gates)
  narration_agent.py       # bi-hourly Telegram status pulses
  journal_agent.py         # 4:15pm daily journal entry
  bot_listener.py          # Telegram command listener (/halt, /close, /pnl)
core/
  ai_router.py             # 3-provider cascade with retry + fallback
  executor.py              # Alpaca order placement + position reconciliation
  market_data.py           # yfinance + Alpaca + RSS news feeds
  market_context.py        # peer confluence, RS vs SPY/sector, earnings window
  gdelt.py                 # GDELT 2.0 global news (geopolitics, oil supply)
  regime.py                # SPY regime classifier (ADX/ATR/VIX)
  chart_reader.py          # candlestick patterns, S/R, RSI divergence
  learning.py              # trade outcomes, lessons, calibration
  telegram_chat.py         # Telegram conversational interface
  state.py                 # SQLite schema + log helpers
tools/
  dashboard.py             # live Streamlit HUD
  backtest.py              # 12-month historical replay
  monte_carlo.py           # edge validation via resampling
  quota_check.py           # live AI quota probe
docs/
  INFRA.md                 # hardware spec for the AI inference rig
config.py                  # tunable risk caps + behavior flags
.env.example               # required API keys (Alpaca, Cerebras, Gemini, Groq, Finnhub)
```

## Running locally

```bash
git clone https://github.com/josephmikhail32-lab/ai-trading-bot.git
cd ai-trading-bot
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env       # fill in your API keys (Alpaca paper is free)
python run_all.py
```

Paper mode is on by default (`PAPER_MODE=True` in `config.py`). Live trading requires flipping that flag and using a funded Alpaca account.

## Status

Currently running in paper mode against $100k Alpaca starting balance. Live equity, regime, recent trades, and strategy stats are visible in the dashboard.

This is a working hobby project, not investment advice or a product. Don't trade real money based on anything here without doing your own backtest.

