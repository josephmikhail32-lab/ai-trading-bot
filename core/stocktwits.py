"""
Stocktwits free public API. No auth required, 200 req/hr per IP.
Endpoints:
  - /streams/symbol/{TICKER}.json  -> last 30 messages with optional bull/bear sentiment
  - /trending/symbols.json          -> what retail is talking about right now

This is the X/Twitter replacement — purpose-built for stock chatter, free.
"""
import requests
from collections import Counter

_BASE = "https://api.stocktwits.com/api/2"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
}
_blocked_warned = False


def _is_blocked(resp) -> bool:
    """Stocktwits has put their formerly-free public API behind Cloudflare.
    A 403 returning HTML means we're blocked. Returns True if so."""
    global _blocked_warned
    if resp.status_code == 403 and "text/html" in resp.headers.get("content-type", ""):
        if not _blocked_warned:
            try:
                from core.state import log
                log("stocktwits", "Stocktwits API is Cloudflare-blocked — sentiment data unavailable. "
                                   "Consider switching to finnhub.io (free tier needs an API key).", "WARN")
            except Exception:
                pass
            _blocked_warned = True
        return True
    return False


def get_trending_tickers(limit: int = 15) -> list[str]:
    """Tickers with the biggest message-volume spike right now."""
    try:
        resp = requests.get(f"{_BASE}/trending/symbols.json",
                             headers=_HEADERS, timeout=8)
        if _is_blocked(resp) or resp.status_code != 200:
            return []
        data = resp.json()
        return [s["symbol"] for s in data.get("symbols", [])][:limit]
    except Exception:
        return []


def get_ticker_sentiment(ticker: str) -> dict:
    """Pull the last 30 messages for a ticker and aggregate bull/bear sentiment.
    Returns:
      {"ticker": "AAPL", "bull": 18, "bear": 4, "neutral": 8, "bull_pct": 0.69,
       "message_count": 30, "recent_titles": ["..."]}
    """
    try:
        resp = requests.get(f"{_BASE}/streams/symbol/{ticker}.json",
                             headers=_HEADERS, timeout=8)
        if _is_blocked(resp) or resp.status_code != 200:
            return {"ticker": ticker, "available": False}
        messages = resp.json().get("messages", [])
        counts = Counter()
        recent = []
        for m in messages:
            entities = m.get("entities", {})
            sent = (entities.get("sentiment") or {}).get("basic")
            if sent == "Bullish":
                counts["bull"] += 1
            elif sent == "Bearish":
                counts["bear"] += 1
            else:
                counts["neutral"] += 1
            body = m.get("body", "")
            if body and len(recent) < 3:
                recent.append(body[:140])
        total_dir = counts["bull"] + counts["bear"]
        bull_pct = counts["bull"] / total_dir if total_dir else 0.5
        return {
            "ticker": ticker,
            "available": True,
            "bull": counts["bull"],
            "bear": counts["bear"],
            "neutral": counts["neutral"],
            "bull_pct": round(bull_pct, 2),
            "message_count": len(messages),
            "recent_titles": recent,
        }
    except Exception:
        return {"ticker": ticker, "available": False}


def get_sentiment_batch(tickers: list[str], limit: int = 8) -> list[dict]:
    """Return sentiment for up to `limit` tickers. Rate-limit safe at 8 = 8 req."""
    out = []
    for t in tickers[:limit]:
        s = get_ticker_sentiment(t)
        if s.get("available"):
            out.append(s)
    return out
