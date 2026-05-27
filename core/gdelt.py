"""
GDELT 2.0 DOC API — free, no auth, near-real-time global news.

Covers geopolitical events, oil supply/disruption, central banks, conflicts,
and other macro signals the US-financial-press feeds miss. Used by
research_agent to broaden context for crude oil (USO) and broad-market regime
detection.

Endpoint reference: https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/
Query themes: https://blog.gdeltproject.org/gdelt-2-0-our-global-world-in-realtime/
"""
import time
import requests
from datetime import datetime

_BASE = "https://api.gdeltproject.org/api/v2/doc/doc"
_CACHE: dict[str, dict] = {}
_TTL = 600  # 10 min — GDELT updates every 15 min anyway


def _query(query: str, max_records: int = 25, timespan: str = "4h") -> list[dict]:
    """Returns list of {title, summary, published, source, url, country}.
    Empty list on any failure — never raises."""
    cache_key = f"{query}|{max_records}|{timespan}"
    now = time.time()
    cached = _CACHE.get(cache_key)
    if cached and now - cached["t"] < _TTL:
        return cached["data"]

    try:
        r = requests.get(
            _BASE,
            params={
                "query": query,
                "mode": "ArtList",
                "format": "json",
                "maxrecords": max_records,
                "timespan": timespan,
                "sort": "DateDesc",
            },
            timeout=20,
            headers={"User-Agent": "trading-agent/1.0"},
        )
        if r.status_code != 200 or not r.text.strip():
            return []
        # GDELT returns text/plain even when JSON — parse explicitly
        try:
            data = r.json()
        except Exception:
            return []
        out = []
        for art in data.get("articles", []):
            out.append({
                "title": art.get("title", "")[:240],
                "summary": "",  # GDELT doesn't return summaries on free tier
                "published": art.get("seendate", ""),
                "source": art.get("domain", "gdelt"),
                "url": art.get("url", ""),
                "country": art.get("sourcecountry", ""),
            })
        _CACHE[cache_key] = {"t": now, "data": out}
        return out
    except Exception:
        return []


def get_oil_geopolitics(max_records: int = 12) -> list[dict]:
    """Oil supply, OPEC, sanctions, refinery / pipeline events.
    USO and energy-sector exposure depends on this."""
    return _query(
        '(oil OR crude OR OPEC OR refinery OR pipeline OR sanctions) sourcelang:eng',
        max_records=max_records,
        timespan="6h",
    )


def get_geopolitical_risk(max_records: int = 10) -> list[dict]:
    """Conflicts, military movements, political instability — drives risk-off regime."""
    return _query(
        '(conflict OR military OR invasion OR ceasefire OR sanctions OR escalation) sourcelang:eng',
        max_records=max_records,
        timespan="6h",
    )


def get_central_bank_news(max_records: int = 8) -> list[dict]:
    """Fed, ECB, BoJ, PBOC — direct equity/rates impact."""
    return _query(
        '("Federal Reserve" OR Powell OR ECB OR Lagarde OR "rate decision" OR "interest rates") sourcelang:eng',
        max_records=max_records,
        timespan="12h",
    )


def get_all_global_signal(max_total: int = 25) -> list[dict]:
    """One combined query for the full global-context picture.

    GDELT enforces ~1 request per 5 seconds. Hitting it three times back-to-back
    triggers 429s, so we OR the three intent buckets into a single call.
    """
    combined = (
        '('
        'oil OR crude OR OPEC OR refinery OR pipeline OR '
        'conflict OR military OR invasion OR ceasefire OR sanctions OR '
        '"Federal Reserve" OR Powell OR ECB OR Lagarde OR "rate decision"'
        ') sourcelang:eng'
    )
    out = _query(combined, max_records=max_total, timespan="6h")
    # Dedupe by URL just in case
    seen = set()
    unique = []
    for h in out:
        u = h.get("url", "")
        if u and u in seen:
            continue
        seen.add(u)
        unique.append(h)
    return unique[:max_total]
