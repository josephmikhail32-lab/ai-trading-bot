from datetime import datetime
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import log, get_watchlist, set_daily_plan, init_db
from core.market_data import get_futures_data, get_gap_pct
from core.claude_brain import analyze_premarket

AGENT = "premarket"


def run():
    init_db()
    log(AGENT, "Pre-market analysis starting")

    futures = get_futures_data()
    log(AGENT, f"Futures: {futures}")

    watchlist = get_watchlist()
    if not watchlist:
        log(AGENT, "Watchlist empty — using defaults", "WARN")
        watchlist = ["AAPL", "TSLA", "NVDA", "SPY", "QQQ"]

    gaps = {}
    for ticker in watchlist:
        try:
            gaps[ticker] = round(get_gap_pct(ticker), 2)
        except Exception as e:
            log(AGENT, f"Gap fetch failed {ticker}: {e}", "WARN")
            gaps[ticker] = 0.0

    log(AGENT, f"Gap %: {gaps}")

    try:
        result = analyze_premarket(futures, gaps, watchlist)
    except Exception as e:
        log(AGENT, f"Claude pre-market analysis failed: {e}", "ERROR")
        result = {"bias": "neutral", "top_tickers": watchlist[:5], "priorities": "No analysis available", "reasoning": ""}

    today = datetime.now().date().isoformat()
    set_daily_plan(
        date=today,
        tickers=result.get("top_tickers", watchlist[:5]),
        bias=result.get("bias", "neutral"),
        priorities=result.get("priorities", ""),
    )
    log(AGENT, f"Daily plan set | bias={result.get('bias')} | tickers={result.get('top_tickers')} | {result.get('priorities')}")


if __name__ == "__main__":
    run()
