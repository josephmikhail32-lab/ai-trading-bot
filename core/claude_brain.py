"""
Decision layer. Routes all prompts through the AI router (smart vs light tier),
injects rich context (chart + macro + news + lessons), enforces hard risk gates,
and applies probability calibration — only fires entries when AI's estimated
win probability beats the implied breakeven probability of the R/R setup.
"""
import json
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.ai_router import ask_smart, ask_light, parse_json as _parse_json


REAL_MONEY_PREAMBLE = (
    "CRITICAL CONTEXT: You are managing REAL CAPITAL on a paper account that is being trained "
    "for live deployment. Every trade you greenlight will eventually be placed with real money. "
    "Losses are permanent. Bad calls erode trust and capital. Be a professional risk manager: "
    "your default answer is NO unless you see a high-probability setup with a clear edge and "
    "asymmetric risk/reward. Do NOT generate noise trades to look busy. Capital preservation "
    "ranks above profit. If the setup is mediocre, skip it — there will always be another trade."
)


def _historical_block() -> str:
    """Inject the curated 2-year market history file as background context.
    Re-read each call so manual updates take effect without a process restart."""
    try:
        path = os.path.join(os.path.dirname(__file__), "historical_context.md")
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        return "\n\n=== HISTORICAL MARKET CONTEXT (last 24 months) ===\n" + content
    except Exception:
        return ""


def _lessons_block(strategy: str, ticker: str = None) -> str:
    if not config.INJECT_LESSONS:
        return ""
    try:
        from core.learning import get_relevant_lessons
        lessons = get_relevant_lessons(strategy, ticker, limit=5)
    except Exception:
        return ""
    if not lessons:
        return ""
    return ("\n\n=== HARD-WON LESSONS FROM PAST LOSING TRADES (do not repeat these mistakes) ===\n"
            + "\n".join(f"- {l}" for l in lessons))


def _macro_block() -> str:
    """Pull the full macro snapshot (VIX, yields, DXY, FRED data) and recent
    news headlines into a labeled prompt section. This is the data the bot
    used to fetch and throw away — now we actually use it."""
    try:
        from core.market_data import get_macro_context, get_news_headlines
        macro = get_macro_context()
        headlines = get_news_headlines(max_items=10)
    except Exception:
        return ""

    lines = ["\n\n=== MACRO + NEWS CONTEXT ==="]
    vix = macro.get("vix", {})
    if vix:
        lines.append(f"VIX: {vix.get('vix')} ({vix.get('fear_level')})")
    if macro.get("ten_year_yield") is not None:
        lines.append(f"10yr Treasury: {macro.get('ten_year_yield')}%")
    if macro.get("dxy") is not None:
        lines.append(f"DXY: {macro.get('dxy')}")
    if macro.get("fed_funds_rate") is not None:
        lines.append(f"Fed Funds Rate: {macro.get('fed_funds_rate')}%")
    if macro.get("cpi_yoy") is not None:
        lines.append(f"CPI: {macro.get('cpi_yoy')}")
    if macro.get("unemployment") is not None:
        lines.append(f"Unemployment: {macro.get('unemployment')}%")
    if headlines:
        lines.append("\nTop headlines (last cycle):")
        for h in headlines[:5]:
            lines.append(f"  - [{h.get('source','')}] {h.get('title','')[:150]}")
    return "\n".join(lines)


def _memory_block() -> str:
    """Pull recent daily journal entries + crypto research cache (Layer 5).
    Empty until journal/cache are populated."""
    try:
        from core.state import _conn
        with _conn() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS market_journal (
                date TEXT PRIMARY KEY, summary TEXT, regime TEXT, created_at TEXT
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS crypto_context (
                id INTEGER PRIMARY KEY CHECK (id=1), summary TEXT, updated_at TEXT
            )""")
            j = con.execute("SELECT date, summary, regime FROM market_journal ORDER BY date DESC LIMIT 5").fetchall()
            c = con.execute("SELECT summary, updated_at FROM crypto_context WHERE id=1").fetchone()
    except Exception:
        return ""

    out = []
    if j:
        out.append("\n\n=== RECENT DAILY JOURNAL (your own past notes — use these) ===")
        for r in j:
            out.append(f"  [{r['date']} | regime: {r['regime']}] {r['summary'][:300]}")
    if c and c["summary"]:
        out.append(f"\n=== CRYPTO RESEARCH (updated {c['updated_at']}) ===")
        out.append(f"  {c['summary'][:500]}")
    return "\n".join(out)


# ---------- Public functions ----------

def analyze_sentiment(headlines: list[dict]) -> dict:
    system = (
        REAL_MONEY_PREAMBLE + "\n\n"
        "You are a senior macro analyst. Read the headlines and produce a sentiment read for the next session. "
        "Return ONLY valid JSON: {\"macro_sentiment\": \"bullish|bearish|neutral\", \"score\": <-1.0 to 1.0>, "
        "\"tickers\": [\"TICK1\", \"TICK2\"], \"reasoning\": \"<1 sentence>\"}. "
        "Be honest. If signals conflict, say neutral — never force a directional view."
    )
    headlines_text = "\n".join(f"- {h['title']}" for h in headlines[:15])
    return _parse_json(ask_smart(system, f"Headlines:\n{headlines_text}"))


def analyze_premarket(futures: dict, gaps: dict, watchlist: list[str]) -> dict:
    system = (
        REAL_MONEY_PREAMBLE + "\n\n"
        "You are a head trader writing the morning game plan. Identify the 3-5 tickers most worth watching today "
        "and the dominant bias. Return ONLY valid JSON: "
        "{\"bias\": \"bullish|bearish|neutral\", \"top_tickers\": [\"TICK\",...], "
        "\"priorities\": \"<2-3 sentences on what to watch>\", \"reasoning\": \"<1 sentence>\"}. "
        "Default to a smaller focused watchlist over a long one. Quality > quantity."
        + _macro_block()
        + _memory_block()
        + _historical_block()
        + _lessons_block("premarket")
    )
    user = (
        f"Overnight futures: {json.dumps(futures)}\n"
        f"Pre-market gap percentages: {json.dumps(gaps)}\n"
        f"Research watchlist: {watchlist}"
    )
    # Bump max_tokens — the historical/lessons/macro blocks consume reply budget
    # and a truncated JSON falls back to a generic plan, which is no plan at all.
    return _parse_json(ask_smart(system, user, max_tokens=1800))


def evaluate_trade_entry(ticker: str, strategy: str, indicators: dict,
                          bias: str, account_value: float) -> dict:
    """Returns the trade decision after applying every gate:
       - AI's estimated win probability
       - Probability calibration vs implied breakeven from R/R
       - Hard 2:1 R/R rule
       - Calibrated confidence threshold from past paper results"""
    system = (
        REAL_MONEY_PREAMBLE + "\n\n"
        "You are a hedge fund risk manager evaluating a SPECIFIC trade entry. "
        "The 'side' field tells you whether this is a LONG (bet price goes up) or "
        "SHORT (bet price goes down) setup — apply rules appropriate to that direction. "
        "You receive chart-structure fields in addition to indicators: "
        "candle_pattern, candle_bias, support, resistance, support_dist_pct, "
        "resistance_dist_pct, rsi_divergence, hourly_trend, daily_trend, "
        "confluence (strong_bull_confluence | mild_bull_lean | mixed_signals | "
        "mild_bear_lean | strong_bear_confluence), bull_signals, bear_signals. "
        "You ALSO receive market context fields: "
        "vs_spy (ticker % move minus SPY % move today — positive = outperforming), "
        "vs_sector (ticker % move minus its sector ETF % move — positive = leading sector), "
        "sector_etf (the sector this ticker belongs to), "
        "peer_moves (recent moves of correlated names — semis sympathy, EV sympathy, energy sympathy), "
        "peer_same_direction_count / peer_total_count (how many peers confirm the move), "
        "days_to_earnings (skip entries within 24h, already filtered upstream — but factor risk if 2-3d out), "
        "recent_headlines + news_sentiment (per-ticker Finnhub news in last day). "
        "USE THESE CONTEXT FIELDS to upgrade confidence: a long with vs_spy > +0.5%, vs_sector > +0.3%, "
        "and 2+ peers same direction is a STRONG setup. A long with vs_spy < 0 and peers diverging "
        "is a WEAK setup even if technicals look clean. "
        "Apply these non-negotiable rules: "
        "(1) Risk/reward must be >= 2:1 (target_pct >= 2x stop_pct). Target and stop are PERCENTAGES from entry. "
        "(2) Do NOT enter against the daily AND hourly trend together — that's a falling-knife trade for longs, a short squeeze setup for shorts. "
        "(3) Volume must confirm — fade thin-volume breakouts. "
        "(4) Watch the wall: for LONGS, resistance limits target room; for SHORTS, support limits target room. If the relevant wall is within target distance, lower target or SKIP. "
        "(5) For LONGS: bullish candle + bullish RSI divergence + bull confluence = strong setup. Bearish confluence on a long = SKIP. "
        "(6) For SHORTS: bearish candle + bearish RSI divergence + bear confluence = strong setup. Bullish confluence on a short = SKIP. "
        "(7) RSI extremes alone are NOT a signal. "
        "(8) When in doubt, SKIP. There's no reward for trading more — only for trading well. "
        f"(9) Report confidence 0.0-1.0. Below {config.MIN_CONFIDENCE} = SKIP. "
        "(10) ALSO report 'win_probability' (0.0-1.0): your honest estimate that this trade hits target before stop. "
        "    Be calibrated, NOT optimistic. A 'great setup' is maybe 60-65%, not 90%. "
        "Return ONLY valid JSON: {\"enter\": true|false, \"confidence\": <0.0-1.0>, "
        "\"win_probability\": <0.0-1.0>, "
        "\"reason\": \"<1 sentence stating WHY this setup has edge in the given direction>\", "
        "\"stop_pct\": <0.5-3.0>, \"target_pct\": <1.0-6.0>}"
        + _macro_block()
        + _memory_block()
        + _historical_block()
        + _lessons_block(strategy, ticker)
    )
    from config import MAX_POSITION_PCT
    position_size = account_value * MAX_POSITION_PCT
    user = (
        f"Ticker: {ticker}\nStrategy: {strategy}\nMarket bias: {bias}\n"
        f"Indicators: {json.dumps(indicators)}\nMax position size available: ${position_size:.0f}"
    )
    result = _parse_json(ask_smart(system, user, max_tokens=2048))

    # Calibrated confidence threshold
    threshold = config.MIN_CONFIDENCE
    if config.USE_CALIBRATED_CONFIDENCE:
        try:
            from core.learning import get_calibrated_min_confidence
            threshold = get_calibrated_min_confidence()
        except Exception:
            pass
    if result.get("enter") and result.get("confidence", 0) < threshold:
        result["enter"] = False
        result["reason"] = f"Confidence {result.get('confidence', 0):.2f} below threshold {threshold:.2f}"

    # Hard 2:1 R/R rule
    if result.get("enter"):
        stop = result.get("stop_pct", 1.5)
        target = result.get("target_pct", 3.0)
        if target < stop * 2:
            result["enter"] = False
            result["reason"] = f"R/R {target/stop:.2f} below required 2:1"

    # PROBABILITY CALIBRATION GATE (professional-grade)
    # A 2:1 R/R setup needs >33% win rate to be profitable. We require a 7-point
    # edge over implied breakeven so we only fire when the math truly favors us.
    if result.get("enter"):
        stop = result.get("stop_pct", 1.5)
        target = result.get("target_pct", 3.0)
        rr_ratio = target / stop if stop else 2.0
        implied_breakeven = 1 / (1 + rr_ratio)  # e.g. 2:1 -> 0.333
        win_prob = result.get("win_probability", 0)
        edge = win_prob - implied_breakeven
        result["implied_breakeven"] = round(implied_breakeven, 3)
        result["edge"] = round(edge, 3)
        if edge < 0.07:
            result["enter"] = False
            result["reason"] = (f"Insufficient edge: win_prob={win_prob:.2f} vs implied breakeven "
                                  f"{implied_breakeven:.2f} (need +7pt edge, got {edge:+.2f})")
    return result


def evaluate_btc_signal(price: float, indicators: dict, current_position: dict | None) -> dict:
    """Light-tier for routine per-coin scanning to conserve smart-tier tokens."""
    system = (
        REAL_MONEY_PREAMBLE + "\n\n"
        "You are a crypto desk trader managing a real position. "
        "Crypto moves fast and brutal — bad entries get punished within minutes. "
        "You may receive structural chart fields alongside the standard indicators: "
        "candle_pattern, candle_bias, support, resistance, support_dist_pct, resistance_dist_pct, "
        "rsi_divergence, hourly_trend, daily_trend, confluence "
        "(strong_bull_confluence | mild_bull_lean | mixed_signals | mild_bear_lean | strong_bear_confluence), "
        "bull_signals, bear_signals. Use them — they're the structural read. "
        "Rules: "
        "(1) Only call BUY on a clear edge: oversold RSI with bullish divergence, bullish candle pattern + bull confluence, "
        "MACD cross above signal with hourly trend up, clean breakout from a tight range. "
        "(2) Bearish confluence + no position = HOLD. Never knife-catch. "
        "(3) If resistance is less than 1% above and you'd be buying, HOLD — no room. "
        "(4) If indicators show data_quality=no_bars, HOLD (insufficient data). "
        f"(5) Confidence below {config.MIN_CONFIDENCE} = HOLD. "
        "Return ONLY valid JSON: {\"action\": \"buy|sell|hold\", \"reason\": \"<1 sentence>\", "
        "\"confidence\": <0.0-1.0>}"
        + _memory_block()
        + _historical_block()
        + _lessons_block("btc", "BTC-USD")
    )
    user = (
        f"BTC price: ${price:,.2f}\n"
        f"Indicators: {json.dumps(indicators)}\n"
        f"Current position: {json.dumps(current_position)}"
    )
    result = _parse_json(ask_light(system, user, max_tokens=400))
    if result.get("action") in ("buy", "sell") and result.get("confidence", 0) < config.MIN_CONFIDENCE:
        result["action"] = "hold"
        result["reason"] = f"Confidence {result.get('confidence', 0):.2f} below threshold {config.MIN_CONFIDENCE}"
    return result


def evaluate_options_signal(ticker: str, unusual_activity: dict, bias: str) -> dict:
    system = (
        REAL_MONEY_PREAMBLE + "\n\n"
        "You are an options flow trader. Options decay every second — you must have BOTH directional "
        "conviction AND time conviction (the move must play out before theta destroys the premium). "
        "Defined-risk spreads only — NEVER naked options. "
        f"Confidence below {config.MIN_CONFIDENCE} = SKIP. "
        "Return ONLY valid JSON: {\"enter\": true|false, \"confidence\": <0.0-1.0>, "
        "\"spread_type\": \"bull_call|bear_put|skip\", "
        "\"reason\": \"<1 sentence>\", \"max_risk_pct\": <0.5-2.0>}"
        + _macro_block()
        + _historical_block()
        + _lessons_block("options", ticker)
    )
    user = (
        f"Ticker: {ticker}\nMarket bias: {bias}\n"
        f"Unusual options activity: {json.dumps(unusual_activity)}"
    )
    result = _parse_json(ask_smart(system, user))
    if result.get("enter") and result.get("confidence", 0) < config.MIN_CONFIDENCE:
        result["enter"] = False
        result["reason"] = f"Confidence {result.get('confidence', 0):.2f} below threshold {config.MIN_CONFIDENCE}"
    return result
