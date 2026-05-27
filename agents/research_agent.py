import time
import json
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import log, set_watchlist, is_halted, init_db
from core.market_data import get_news_headlines, get_macro_context, get_insider_trades, get_earnings_calendar
from core.claude_brain import analyze_sentiment
from core.stocktwits import get_trending_tickers, get_sentiment_batch
from core.gdelt import get_all_global_signal

AGENT = "research"

SEED_TICKERS = ["USO", "AMD", "NVDA", "TSLA", "AAPL", "META", "GOOGL", "MSFT", "AMZN", "SPY", "QQQ"]


def run_once():
    log(AGENT, "Starting research cycle")

    # Pull all data sources in parallel context
    headlines = get_news_headlines(max_items=25)

    # GDELT 2.0 global signal — geopolitics, oil supply, central banks, world events.
    # Complements the US-financial-press feeds with overseas / macro signal.
    try:
        gdelt = get_all_global_signal(max_total=15)
        for h in gdelt:
            headlines.append({
                "title": h.get("title", ""),
                "summary": "",
                "published": h.get("published", ""),
                "source": f"GDELT/{h.get('source','')}/{h.get('country','')}",
            })
        if gdelt:
            log(AGENT, f"GDELT: +{len(gdelt)} global headlines")
    except Exception as e:
        log(AGENT, f"GDELT fetch failed: {e}", "WARN")

    macro = get_macro_context()
    insiders = get_insider_trades(limit=10)
    earnings = get_earnings_calendar()

    # Stocktwits: what retail is talking about + per-ticker sentiment on the seeds
    trending = get_trending_tickers(limit=10)
    sentiment_tickers = list(dict.fromkeys((trending or []) + SEED_TICKERS))[:10]
    twit_sentiment = get_sentiment_batch(sentiment_tickers, limit=8)
    if trending:
        log(AGENT, f"Stocktwits trending: {trending[:8]}")
    if twit_sentiment:
        bull_lean = [s for s in twit_sentiment if s["bull_pct"] >= 0.65 and s["message_count"] >= 10]
        if bull_lean:
            summary = ", ".join(f"{s['ticker']} {int(s['bull_pct']*100)}%" for s in bull_lean[:5])
            log(AGENT, f"Strong retail bull sentiment: {summary}")

    if not headlines:
        log(AGENT, "No headlines retrieved", "WARN")
        return

    # Log macro snapshot
    vix = macro.get("vix", {})
    if vix:
        log(AGENT, f"VIX={vix.get('vix')} ({vix.get('fear_level')}) | 10yr={macro.get('ten_year_yield')} | DXY={macro.get('dxy')}")

    # Log insider activity
    insider_buys = [i for i in insiders if "P" in i.get("trade_type", "")]
    if insider_buys:
        log(AGENT, f"Insider buys detected: {[i['ticker'] for i in insider_buys[:5]]}")

    # Log earnings coming up
    if earnings:
        log(AGENT, f"Upcoming earnings: {[e['ticker'] + ' ' + e.get('earnings_date','') for e in earnings[:4]]}")

    try:
        result = analyze_sentiment_rich(headlines, macro, insiders, earnings,
                                          trending=trending, twit_sentiment=twit_sentiment)
    except Exception as e:
        log(AGENT, f"Groq analysis failed: {e}", "ERROR")
        return

    sentiment_score = result.get("score", 0)
    macro_view = result.get("macro_sentiment", "neutral")
    groq_tickers = result.get("tickers", [])
    reasoning = result.get("reasoning", "")

    # Seeds come first so pinned tickers (e.g. USO) survive every research cycle.
    # Groq's picks fill the remaining slots after the seed list.
    combined = list(dict.fromkeys(SEED_TICKERS + groq_tickers))
    top = combined[: config.WATCHLIST_SIZE]

    watchlist_items = [
        {"ticker": t, "score": sentiment_score if t in groq_tickers else sentiment_score * 0.5, "source": "research"}
        for t in top
    ]
    set_watchlist(watchlist_items)
    log(AGENT, f"Watchlist updated | macro={macro_view} score={sentiment_score:.2f} | {reasoning}")
    log(AGENT, f"Top tickers: {top}")


def analyze_sentiment_rich(headlines, macro, insiders, earnings,
                            trending=None, twit_sentiment=None) -> dict:
    from groq import Groq
    client = Groq(api_key=config.GROQ_API_KEY)

    system = (
        "You are a senior quantitative analyst at a hedge fund. "
        "You have access to news, macro indicators, insider trades, earnings data, "
        "and retail-trader sentiment from Stocktwits. "
        "Analyze all signals and return ONLY valid JSON: "
        "{\"macro_sentiment\": \"bullish|bearish|neutral\", "
        "\"score\": <-1.0 to 1.0>, "
        "\"tickers\": [\"TICK1\",\"TICK2\",...], "
        "\"reasoning\": \"<2 sentences max>\"}"
        "\n\nRanking signals by importance: insider buying > macro indicators > "
        "earnings catalysts > news sentiment > retail sentiment. "
        "Retail sentiment is a CONTRARIAN signal at extremes — when retail is 90% bullish "
        "on a name, that's often a top."
    )

    vix_info = macro.get("vix", {})
    user = (
        f"=== MACRO CONTEXT ===\n"
        f"VIX: {vix_info.get('vix', 'N/A')} ({vix_info.get('fear_level', 'N/A')})\n"
        f"10yr Treasury Yield: {macro.get('ten_year_yield', 'N/A')}%\n"
        f"Dollar Index (DXY): {macro.get('dxy', 'N/A')}\n"
        f"Fed Funds Rate: {macro.get('fed_funds_rate', 'N/A')}%\n"
        f"CPI YoY: {macro.get('cpi_yoy', 'N/A')}\n"
        f"Unemployment: {macro.get('unemployment', 'N/A')}%\n\n"
        f"=== INSIDER TRADES (last 7 days) ===\n"
        + (json.dumps(insiders[:8], indent=2) if insiders else "No recent insider data\n")
        + f"\n\n=== UPCOMING EARNINGS ===\n"
        + (json.dumps(earnings[:6], indent=2) if earnings else "No upcoming earnings\n")
        + f"\n\n=== STOCKTWITS TRENDING (retail attention) ===\n"
        + (", ".join(trending) if trending else "no data")
        + f"\n\n=== STOCKTWITS SENTIMENT (per ticker) ===\n"
        + ("\n".join(
            f"{s['ticker']}: bull={s['bull']} bear={s['bear']} ({s['bull_pct']:.0%} bullish, {s['message_count']} msgs)"
            for s in (twit_sentiment or [])
        ) if twit_sentiment else "no data")
        + f"\n\n=== NEWS HEADLINES ===\n"
        + "\n".join(f"[{h.get('source','')}] {h['title']}" for h in headlines[:20])
    )

    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=512,
        temperature=0.1,
    )
    raw = response.choices[0].message.content.strip()
    import json as _json
    try:
        return _json.loads(raw)
    except _json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}") + 1
        return _json.loads(raw[start:end])


def run_loop():
    init_db()
    log(AGENT, "Research agent started — Yahoo Finance + MarketWatch + CNBC + Reuters + WSJ + FRED + OpenInsider")
    while True:
        if not is_halted():
            try:
                run_once()
            except Exception as e:
                log(AGENT, f"Unhandled error: {e}", "ERROR")
        else:
            log(AGENT, "System halted — skipping cycle", "WARN")
        time.sleep(config.RESEARCH_INTERVAL_MIN * 60)


if __name__ == "__main__":
    run_loop()
