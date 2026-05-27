"""
Daily market journal. Runs after the close (4:15 PM ET) every weekday.
Pulls today's price action, trades, key macro events, and asks the AI to
write a concise journal entry. Stored in state.db and read by every future
prompt via claude_brain._memory_block().

Also runs a separate crypto research pass every 4 hours so the bitcoin agent
has standing narrative context instead of going blind on candles.
"""
import time
import json
from datetime import datetime, timedelta
import pytz
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import _conn, log, init_db, get_today_pnl

AGENT = "journal"
ET = pytz.timezone(config.MARKET_TZ)


def _ensure_tables():
    with _conn() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS market_journal (
                date TEXT PRIMARY KEY,
                summary TEXT,
                regime TEXT,
                created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS crypto_context (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                summary TEXT,
                updated_at TEXT
            );
        """)


def write_daily_journal():
    """Generate today's market journal entry and save it."""
    from core.ai_router import ask_smart
    from core.market_data import get_macro_context, get_news_headlines, get_daily

    today = datetime.now(ET).date().isoformat()

    # Today's trade outcomes
    with _conn() as con:
        trades = con.execute(
            "SELECT ticker, strategy, outcome, pnl, r_multiple, entry_reasoning "
            "FROM trade_outcomes WHERE exit_ts LIKE ? OR entry_ts LIKE ? ORDER BY id DESC LIMIT 30",
            (f"{today}%", f"{today}%")
        ).fetchall()
    trades_summary = [
        {"ticker": t["ticker"], "strategy": t["strategy"], "outcome": t["outcome"],
         "pnl": t["pnl"], "r": t["r_multiple"]}
        for t in trades
    ]

    # Macro + price action snapshot
    macro = get_macro_context()
    headlines = get_news_headlines(max_items=8)

    # SPY position vs 200MA = regime tag
    regime = "unknown"
    try:
        spy = get_daily("SPY", period="300d")
        if len(spy) >= 200:
            close = float(spy["Close"].iloc[-1])
            ma200 = float(spy["Close"].rolling(200).mean().iloc[-1])
            regime = "risk_on_uptrend" if close > ma200 * 1.02 else \
                     "risk_off_downtrend" if close < ma200 * 0.98 else \
                     "near_200ma_chop"
    except Exception:
        pass

    pnl_today = get_today_pnl()

    system = (
        "You are writing tonight's market journal entry for tomorrow's-you to read. "
        "Be concise (under 200 words). Cover: regime read, what worked / didn't, key macro events, "
        "what to watch tomorrow. Plain prose. No headers. No hedging language. "
        "This goes into a database that future trade decisions will read — make it useful."
    )
    user = (
        f"Date: {today}\nMarket regime: {regime}\n"
        f"Today's P&L: ${pnl_today:+.2f}\n"
        f"Today's trades: {json.dumps(trades_summary, indent=2)}\n"
        f"Macro: {json.dumps(macro, default=str)}\n"
        f"Top headlines:\n" + "\n".join(f"- {h.get('title', '')[:140]}" for h in headlines[:6])
    )

    summary = ask_smart(system, user, max_tokens=400, temperature=0.3)

    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO market_journal (date, summary, regime, created_at) "
            "VALUES (?, ?, ?, ?)",
            (today, summary, regime, ts)
        )
    log(AGENT, f"Wrote journal entry for {today} ({regime}, {len(trades_summary)} trades, pnl=${pnl_today:+.2f})")


def update_crypto_context():
    """Build a standing narrative for the crypto market that bitcoin_agent's
    routine scans can lean on instead of going purely on candles."""
    from core.ai_router import ask_smart
    from core.executor import get_crypto_price, get_crypto_bars
    from core.market_data import get_news_headlines

    snapshot = {}
    try:
        btc_price = get_crypto_price("BTC/USD")
        eth_price = get_crypto_price("ETH/USD")
        snapshot["btc"] = round(btc_price, 2) if btc_price else None
        snapshot["eth"] = round(eth_price, 2) if eth_price else None

        btc_daily = get_crypto_bars("BTC/USD", timeframe_minutes=60, days_back=14)
        if not btc_daily.empty:
            close = float(btc_daily["Close"].iloc[-1])
            wk_ago = float(btc_daily["Close"].iloc[-min(24*7, len(btc_daily))])
            snapshot["btc_7d_change_pct"] = round((close - wk_ago) / wk_ago * 100, 2)

            high_14d = float(btc_daily["High"].max())
            low_14d = float(btc_daily["Low"].min())
            snapshot["btc_14d_range"] = [round(low_14d, 0), round(high_14d, 0)]
    except Exception as e:
        log(AGENT, f"Crypto snapshot partial: {e}", "WARN")

    crypto_headlines = []
    try:
        all_news = get_news_headlines(max_items=20)
        keywords = ("bitcoin", "btc", "crypto", "ethereum", "eth", "binance", "coinbase",
                     "ETF", "stablecoin", "federal reserve", "rate", "inflation")
        crypto_headlines = [
            h for h in all_news
            if any(k.lower() in h.get("title", "").lower() for k in keywords)
        ][:8]
    except Exception:
        pass

    system = (
        "You are the crypto desk strategist writing a short standing narrative for "
        "the trading bot's routine BTC/ETH scans to reference. Cover: macro regime for crypto, "
        "BTC key levels (support/resistance from recent range), whether we're in trend or chop, "
        "any catalyst on deck. Be concise (under 180 words). No hedging."
    )
    user = (
        f"Snapshot: {json.dumps(snapshot)}\n"
        f"Recent crypto-relevant headlines:\n"
        + "\n".join(f"- {h.get('title','')[:140]}" for h in crypto_headlines[:6])
    )

    summary = ask_smart(system, user, max_tokens=350, temperature=0.3)

    ts = datetime.utcnow().isoformat()
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO crypto_context (id, summary, updated_at) VALUES (1, ?, ?)",
            (summary, ts)
        )
    log(AGENT, "Updated crypto research context")


def run_loop():
    """Background loop:
       - Update crypto context every 4 hours (always)
       - Write daily journal at 4:15 PM ET on weekdays (once per day, idempotent)"""
    init_db()
    _ensure_tables()
    log(AGENT, "Journal agent started — daily journal at 4:15 PM ET weekdays (crypto context disabled)")

    last_journal_date = None

    while True:
        try:
            # Crypto context refresh disabled — bot is stock/options only.
            # update_crypto_context() was burning ~6k tokens every 4h on BTC/ETH
            # narrative the bot never reads when crypto agent is off.

            # Daily journal at/after 4:15 PM ET on weekdays, once per day
            now_et = datetime.now(ET)
            if now_et.weekday() < 5 and now_et.hour >= 16 and now_et.minute >= 15:
                today_str = now_et.date().isoformat()
                if last_journal_date != today_str:
                    write_daily_journal()
                    last_journal_date = today_str
        except Exception as e:
            log(AGENT, f"Loop error: {e}", "ERROR")
        time.sleep(60 * 10)  # check every 10 min


if __name__ == "__main__":
    run_loop()
