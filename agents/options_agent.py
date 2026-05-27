import time
from datetime import datetime
import pytz
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import log, get_daily_plan, is_halted, log_trade, init_db
from core.claude_brain import evaluate_options_signal
from core.executor import get_client, account_value

AGENT = "options"
ET = pytz.timezone(config.MARKET_TZ)


def _market_is_open() -> bool:
    """Tolerate transient network/DNS blips — return False and let the loop retry
    rather than letting an exception bubble up and crash the agent thread.
    Also short-circuits on weekends/holidays before touching the network."""
    from core.time_context import equity_market_should_act
    if not equity_market_should_act():
        return False
    try:
        client = get_client()
        return client.get_clock().is_open
    except Exception as e:
        log(AGENT, f"Clock check failed (likely network): {e} — treating as closed", "WARN")
        return False


def _near_close() -> bool:
    now = datetime.now(ET)
    return now >= now.replace(hour=15, minute=55, second=0, microsecond=0)


def _get_options_chain(ticker: str) -> list[dict]:
    client = get_client()
    try:
        from alpaca.data.historical import OptionHistoricalDataClient
        from alpaca.data.requests import OptionChainRequest
        data_client = OptionHistoricalDataClient(
            api_key=config.ALPACA_KEY,
            secret_key=config.ALPACA_SECRET,
        )
        req = OptionChainRequest(underlying_symbol=ticker)
        chain = data_client.get_option_chain(req)
        contracts = []
        for symbol, snapshot in chain.items():
            if not (snapshot.greeks and snapshot.implied_volatility):
                continue
            # Alpaca SDK dropped open_interest and daily_bar on OptionsSnapshot.
            # Fall back to latest_trade.size as a volume proxy and skip OI ratio
            # in _find_unusual_activity (set OI=0 so the >2x check can't fire).
            try:
                vol = int(getattr(snapshot.latest_trade, "size", 0) or 0) if snapshot.latest_trade else 0
            except Exception:
                vol = 0
            contracts.append({
                "symbol": symbol,
                "open_interest": getattr(snapshot, "open_interest", 0) or 0,
                "volume": vol,
                "iv": float(snapshot.implied_volatility),
                "delta": float(snapshot.greeks.delta) if snapshot.greeks.delta else 0,
            })
        return contracts
    except Exception as e:
        log(AGENT, f"Options chain fetch failed {ticker}: {e}", "WARN")
        return []


def _find_unusual_activity(contracts: list[dict]) -> list[dict]:
    unusual = []
    for c in contracts:
        oi = c.get("open_interest", 0)
        vol = c.get("volume", 0)
        if oi > 0 and vol > 2 * oi:
            unusual.append(c)
    return unusual[:3]


def run_once(plan: dict):
    tickers = plan.get("tickers", [])
    bias = plan.get("bias", "neutral")
    client = get_client()
    acct_val = account_value(client)

    for ticker in tickers[:5]:
        try:
            contracts = _get_options_chain(ticker)
            unusual = _find_unusual_activity(contracts)
            if not unusual:
                continue

            log(AGENT, f"Unusual options activity on {ticker}: {len(unusual)} contracts")
            signal = evaluate_options_signal(ticker, {"unusual_contracts": unusual}, bias)

            if not signal.get("enter"):
                log(AGENT, f"Skipping {ticker}: {signal.get('reason', '')}")
                continue

            spread_type = signal.get("spread_type", "skip")
            if spread_type == "skip":
                continue

            max_risk = acct_val * signal.get("max_risk_pct", 1.0) / 100
            log(AGENT, f"Paper options signal: {spread_type} on {ticker} | max risk ${max_risk:.0f} | {signal.get('reason')}")
            log_trade(AGENT, ticker, f"OPTIONS_{spread_type.upper()}", 1, max_risk)

        except Exception as e:
            log(AGENT, f"Options scan error {ticker}: {e}", "ERROR")


def run_loop():
    init_db()
    log(AGENT, "Options agent started")
    while True:
        try:
            if is_halted():
                time.sleep(300)
                continue
            if not _market_is_open() or _near_close():
                time.sleep(60)
                continue

            today = datetime.now(ET).date().isoformat()
            plan = get_daily_plan(today)
            if not plan:
                time.sleep(120)
                continue

            run_once(plan)
        except Exception as e:
            log(AGENT, f"Loop error (will continue): {e}", "ERROR")

        time.sleep(300)


if __name__ == "__main__":
    run_loop()
