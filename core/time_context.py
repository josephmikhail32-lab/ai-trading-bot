"""
Current-time + market-clock context that gets injected into every AI prompt.
Fixes the 'model thinks it's 2023' problem and lets the AI know when the market
is closed, on a holiday, or about to close.

Single source of truth: datetime.now() for clock, Alpaca's clock + calendar
endpoints for market status (already in the stack, just not previously surfaced
to the AI layer).
"""
from datetime import datetime, timedelta
import pytz
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

ET = pytz.timezone(config.MARKET_TZ)

_cached_clock = None
_cached_clock_at = None


def _get_alpaca_clock():
    """Cache Alpaca's clock for 60s to avoid hammering the endpoint from every prompt build."""
    global _cached_clock, _cached_clock_at
    now = datetime.utcnow()
    if _cached_clock and _cached_clock_at and (now - _cached_clock_at).total_seconds() < 60:
        return _cached_clock
    try:
        from core.executor import get_client
        client = get_client()
        clock = client.get_clock()
        _cached_clock = clock
        _cached_clock_at = now
        return clock
    except Exception:
        return None


def current_context() -> dict:
    """Returns a dict of current-time context. Cheap to call (60s cache on clock)."""
    now_et = datetime.now(ET)
    weekday_name = now_et.strftime("%A")
    is_weekend = now_et.weekday() >= 5  # 5=Sat, 6=Sun

    ctx = {
        "current_datetime_et": now_et.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "current_date": now_et.strftime("%Y-%m-%d"),
        "weekday": weekday_name,
        "is_weekend": is_weekend,
    }

    clock = _get_alpaca_clock()
    if clock:
        ctx["market_open"] = bool(clock.is_open)
        # Convert next_open / next_close to ET for human readability
        try:
            no = clock.next_open
            nc = clock.next_close
            if no.tzinfo is None:
                no = pytz.UTC.localize(no)
            if nc.tzinfo is None:
                nc = pytz.UTC.localize(nc)
            ctx["next_market_open"] = no.astimezone(ET).strftime("%A %Y-%m-%d %H:%M ET")
            ctx["next_market_close"] = nc.astimezone(ET).strftime("%A %Y-%m-%d %H:%M ET")
            mins_to_close = (nc - datetime.now(pytz.UTC)).total_seconds() / 60
            if clock.is_open and 0 < mins_to_close <= 30:
                ctx["closing_soon"] = True
                ctx["minutes_to_close"] = int(mins_to_close)
        except Exception:
            pass
    else:
        ctx["market_open"] = None  # clock unavailable

    return ctx


def context_block_for_prompt(extra_lines: list[str] = None) -> str:
    """Render the context as a labelled text block ready to prepend to a system prompt.
    Pass extra_lines to add caller-specific context (e.g. macro snapshot)."""
    c = current_context()
    lines = [
        "=== CURRENT CONTEXT (use this — your training data is months out of date) ===",
        f"Date/time: {c['current_datetime_et']} ({c['weekday']})",
    ]
    if c.get("is_weekend"):
        lines.append("Weekend: US equity markets are CLOSED. Crypto trades 24/7.")
    if "market_open" in c:
        if c["market_open"] is True:
            lines.append("US stock market: OPEN")
            if c.get("closing_soon"):
                lines.append(f"WARNING: Market closes in {c['minutes_to_close']} minutes — favor closing positions over opening new ones.")
            if c.get("next_market_close"):
                lines.append(f"Closes: {c['next_market_close']}")
        elif c["market_open"] is False:
            lines.append("US stock market: CLOSED")
            if c.get("next_market_open"):
                lines.append(f"Next open: {c['next_market_open']}")
    if extra_lines:
        lines.extend(extra_lines)
    lines.append("=== END CONTEXT ===")
    return "\n".join(lines)


def equity_market_should_act() -> bool:
    """Hard gate for stock/options agents. Returns False on weekends, holidays,
    or when the Alpaca clock reports market closed."""
    c = current_context()
    if c.get("is_weekend"):
        return False
    if c.get("market_open") is False:
        return False
    return True
