"""
Market context layer — feeds richer "where does this ticker sit in the broader
market" signals into the AI evaluation step. Four enhancements:

  1. relative_strength_vs_spy / vs_sector
  2. cross-ticker confluence (peer sympathy)
  3. earnings calendar guard (skip entries within 24h of earnings)
  4. finnhub ticker-specific news + sentiment (if FINNHUB_API_KEY set)

Every function caches aggressively so we don't slam yfinance / finnhub on
each 90-second market_agent cycle. Cache TTL is short enough that intraday
moves still surface within minutes.
"""
import time
import sys, os
from datetime import datetime, date
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import log


# ─── In-process caches (no DB, resets on restart) ──────────────────────────
_RS_CACHE: dict[str, dict] = {}      # key: ticker, value: {t, rs_spy, rs_sector, sector}
_PEER_CACHE: dict[str, dict] = {}    # key: ticker, value: {t, peers: [{sym, chg_pct}]}
_EARN_CACHE: dict[str, dict] = {}    # key: ticker, value: {date_str, days_to: int}
_NEWS_CACHE: dict[str, dict] = {}    # key: ticker, value: {t, headlines: list, score: float}

RS_TTL = 300        # 5 min — relative strength refreshes fast enough
PEER_TTL = 300      # 5 min
EARN_TTL = 86400    # 24h — earnings dates don't change intraday
NEWS_TTL = 900      # 15 min


# ─── Sector mapping (ticker → sector ETF) ──────────────────────────────────
# Used for "is the WHOLE sector moving or just this name?" check.
SECTOR_ETF = {
    # Mega-cap tech / semis
    "NVDA": "SOXX",  "AMD": "SOXX",  "AVGO": "SOXX",  "QCOM": "SOXX",
    "INTC": "SOXX",  "MU": "SOXX",   "TSM": "SOXX",   "SOXL": "SOXX",
    # Mega-cap general tech
    "AAPL": "XLK",   "MSFT": "XLK",  "GOOGL": "XLK",  "GOOG": "XLK",
    "META": "XLK",   "ORCL": "XLK",  "CRM": "XLK",    "ADBE": "XLK",
    # Discretionary / EVs
    "TSLA": "XLY",   "AMZN": "XLY",  "RIVN": "XLY",   "LCID": "XLY",
    "NIO": "XLY",    "F": "XLY",     "GM": "XLY",
    # Energy
    "USO": "XLE",    "XOM": "XLE",   "CVX": "XLE",    "OXY": "XLE",
    "COP": "XLE",    "SLB": "XLE",
    # Financials
    "JPM": "XLF",    "BAC": "XLF",   "GS": "XLF",     "MS": "XLF",
    "WFC": "XLF",    "C": "XLF",
    # Healthcare
    "JNJ": "XLV",    "PFE": "XLV",   "UNH": "XLV",    "LLY": "XLV",
    # Indices fall back to themselves
    "SPY": "SPY",    "QQQ": "QQQ",   "IWM": "IWM",    "DIA": "DIA",
}


# ─── Peer mapping (ticker → list of correlated names) ──────────────────────
PEERS = {
    "NVDA": ["AMD", "AVGO", "SOXL"],
    "AMD": ["NVDA", "AVGO", "SOXL"],
    "AVGO": ["NVDA", "AMD", "QCOM"],
    "TSLA": ["RIVN", "LCID", "F"],
    "RIVN": ["TSLA", "LCID"],
    "AAPL": ["MSFT", "GOOGL", "META"],
    "MSFT": ["AAPL", "GOOGL", "META"],
    "META": ["GOOGL", "MSFT", "AAPL"],
    "GOOGL": ["META", "MSFT", "AMZN"],
    "AMZN": ["GOOGL", "MSFT", "META"],
    "USO": ["XLE", "CVX", "XOM"],
    "SPY": ["QQQ", "IWM", "DIA"],
    "QQQ": ["SPY", "XLK", "SOXX"],
}


# ─── Helpers ───────────────────────────────────────────────────────────────
def _intraday_pct(ticker: str) -> float | None:
    """Today's percent change from yesterday's close to current price.
    Returns None if we couldn't compute it (network blip, missing bars)."""
    import yfinance as yf
    try:
        df = yf.download(ticker, period="2d", interval="1d", progress=False, auto_adjust=True)
        if df.empty or len(df) < 2:
            return None
        if hasattr(df.columns, "get_level_values"):
            df.columns = df.columns.get_level_values(0)
        prev_close = float(df["Close"].iloc[-2])
        last = float(df["Close"].iloc[-1])
        return round((last - prev_close) / prev_close * 100, 2)
    except Exception:
        return None


def get_relative_strength(ticker: str) -> dict:
    """Returns ticker's intraday move alongside SPY and its sector ETF.
    AI can read these to spot 'AMD +1.5% while sector flat = real strength'."""
    now = time.time()
    cached = _RS_CACHE.get(ticker)
    if cached and now - cached["t"] < RS_TTL:
        return {k: v for k, v in cached.items() if k != "t"}

    ticker_chg = _intraday_pct(ticker)
    spy_chg = _intraday_pct("SPY")
    sector_etf = SECTOR_ETF.get(ticker)
    sector_chg = _intraday_pct(sector_etf) if sector_etf and sector_etf != ticker else None

    result = {
        "ticker_chg_pct": ticker_chg,
        "spy_chg_pct": spy_chg,
        "sector_etf": sector_etf,
        "sector_chg_pct": sector_chg,
        "vs_spy": round(ticker_chg - spy_chg, 2) if (ticker_chg is not None and spy_chg is not None) else None,
        "vs_sector": round(ticker_chg - sector_chg, 2) if (ticker_chg is not None and sector_chg is not None) else None,
    }
    _RS_CACHE[ticker] = {"t": now, **result}
    return result


def get_peer_confluence(ticker: str) -> dict:
    """For each peer of `ticker`, return today's % move. Used by the AI to
    spot sympathy moves: AMD long + NVDA also up = high-confidence semi rally;
    AMD up but NVDA down = AMD might be a fakeout."""
    now = time.time()
    cached = _PEER_CACHE.get(ticker)
    if cached and now - cached["t"] < PEER_TTL:
        return {"peers": cached["peers"]}

    peer_syms = PEERS.get(ticker, [])
    peers = []
    for p in peer_syms[:4]:  # cap at 4 to bound API calls
        chg = _intraday_pct(p)
        if chg is not None:
            peers.append({"sym": p, "chg_pct": chg})

    # Confluence score: how many peers are moving SAME direction as ticker?
    ticker_chg = _intraday_pct(ticker)
    same_direction = 0
    if ticker_chg is not None and peers:
        for p in peers:
            if (ticker_chg > 0 and p["chg_pct"] > 0) or (ticker_chg < 0 and p["chg_pct"] < 0):
                same_direction += 1

    _PEER_CACHE[ticker] = {"t": now, "peers": peers}
    return {
        "peers": peers,
        "peer_same_direction_count": same_direction,
        "peer_total_count": len(peers),
    }


def get_earnings_window(ticker: str) -> dict:
    """Returns days until next earnings (None if unknown). The AI uses this
    to refuse entries within 24h of a binary earnings event."""
    today = date.today().isoformat()
    cached = _EARN_CACHE.get(ticker)
    if cached and cached.get("checked_on") == today:
        return {"days_to_earnings": cached.get("days_to"), "earnings_date": cached.get("date_str")}

    import yfinance as yf
    try:
        t = yf.Ticker(ticker)
        # Try the newer API first
        try:
            cal = t.get_earnings_dates(limit=4)
        except Exception:
            cal = None
        next_earn = None
        if cal is not None and not cal.empty:
            # Find first future earnings date
            now = datetime.now(cal.index.tz) if cal.index.tz else datetime.now()
            future = cal[cal.index > now]
            if not future.empty:
                next_earn = future.index[0]

        if next_earn is None:
            _EARN_CACHE[ticker] = {"checked_on": today, "days_to": None, "date_str": None}
            return {"days_to_earnings": None, "earnings_date": None}

        days_to = (next_earn.date() - date.today()).days
        date_str = next_earn.date().isoformat()
        _EARN_CACHE[ticker] = {"checked_on": today, "days_to": days_to, "date_str": date_str}
        return {"days_to_earnings": days_to, "earnings_date": date_str}
    except Exception as e:
        log("market_context", f"earnings lookup failed {ticker}: {e}", "WARN")
        _EARN_CACHE[ticker] = {"checked_on": today, "days_to": None, "date_str": None}
        return {"days_to_earnings": None, "earnings_date": None}


def get_ticker_news(ticker: str) -> dict:
    """Last ~4h of ticker-specific news from Finnhub free tier with
    sentiment score (averaged across articles). Returns empty dict if
    FINNHUB_API_KEY not set or the call fails."""
    api_key = getattr(config, "FINNHUB_API_KEY", "") or os.getenv("FINNHUB_API_KEY", "")
    if not api_key:
        return {"headlines": [], "avg_sentiment": None}

    now = time.time()
    cached = _NEWS_CACHE.get(ticker)
    if cached and now - cached["t"] < NEWS_TTL:
        return {"headlines": cached["headlines"], "avg_sentiment": cached["avg_sentiment"]}

    import requests
    from datetime import datetime, timedelta
    try:
        today_str = date.today().isoformat()
        yday_str = (date.today() - timedelta(days=1)).isoformat()
        r = requests.get(
            "https://finnhub.io/api/v1/company-news",
            params={"symbol": ticker, "from": yday_str, "to": today_str, "token": api_key},
            timeout=8,
        )
        if r.status_code != 200:
            return {"headlines": [], "avg_sentiment": None}
        data = r.json()[:6]  # 6 most recent
        headlines = []
        # Finnhub also has /news-sentiment for aggregate score
        sent_score = None
        try:
            sr = requests.get(
                "https://finnhub.io/api/v1/news-sentiment",
                params={"symbol": ticker, "token": api_key},
                timeout=8,
            )
            if sr.status_code == 200:
                sd = sr.json()
                sent_score = sd.get("companyNewsScore")
        except Exception:
            pass
        for n in data:
            headlines.append({
                "headline": n.get("headline", "")[:200],
                "source": n.get("source", ""),
                "datetime": n.get("datetime"),
            })
        result = {"headlines": headlines, "avg_sentiment": sent_score}
        _NEWS_CACHE[ticker] = {"t": now, **result}
        return result
    except Exception as e:
        log("market_context", f"finnhub news failed {ticker}: {e}", "WARN")
        return {"headlines": [], "avg_sentiment": None}


def build_market_context(ticker: str) -> dict:
    """One call to get everything the AI needs about a ticker's broader context.
    Used by market_agent._enter_trade right before the AI call."""
    ctx = {}
    try:
        rs = get_relative_strength(ticker)
        ctx.update(rs)
    except Exception as e:
        log("market_context", f"RS failed {ticker}: {e}", "WARN")
    try:
        peers = get_peer_confluence(ticker)
        ctx["peer_moves"] = peers.get("peers", [])
        ctx["peer_same_direction_count"] = peers.get("peer_same_direction_count")
        ctx["peer_total_count"] = peers.get("peer_total_count")
    except Exception as e:
        log("market_context", f"peers failed {ticker}: {e}", "WARN")
    try:
        earn = get_earnings_window(ticker)
        ctx.update(earn)
    except Exception as e:
        log("market_context", f"earnings failed {ticker}: {e}", "WARN")
    try:
        news = get_ticker_news(ticker)
        if news.get("headlines"):
            ctx["recent_headlines"] = [h["headline"] for h in news["headlines"]]
            ctx["news_sentiment"] = news.get("avg_sentiment")
    except Exception as e:
        log("market_context", f"news failed {ticker}: {e}", "WARN")
    return ctx
