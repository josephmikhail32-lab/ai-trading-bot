"""
Periodic narration agent. Every 2 hours, asks Groq to write a short
'what I've been doing and looking at' summary using the recent log + state,
then sends it to Telegram. Gives Joseph a sense of the bot's activity
without 200 noisy per-evaluation messages.
"""
import time
import json
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import _conn, log, init_db, is_halted, get_today_pnl
from core import alerts

AGENT = "narration"
INTERVAL_SECONDS = 2 * 60 * 60  # 2 hours


_CRYPTO_TOKENS = ("BTC/", "ETH/", "SOL/", "DOGE/", "SUSHI/", "POL/", "RENDER/",
                  "SHIB/", "SKY/", "USDT", "USDC", "BCH/", "AVAX/", "LINK/",
                  "BITCOIN", "ETHEREUM", "CRYPTO", "bitcoin", "crypto")

def _is_crypto_line(agent: str, msg: str) -> bool:
    if agent in ("bitcoin", "btc"):
        return True
    return any(tok in msg for tok in _CRYPTO_TOKENS)


def _gather_recent_activity(hours_back: int = 2) -> dict:
    """Pull aggregated stats from the last N hours of logs.
    Filters out ALL crypto-related rows — bot is stocks/options only.
    Old BTC/ETH log entries linger in the DB and were leaking into the
    narration summary even though the crypto agent is dormant."""
    from datetime import datetime, timedelta
    cutoff = (datetime.utcnow() - timedelta(hours=hours_back)).isoformat()
    with _conn() as con:
        rows = con.execute(
            "SELECT agent, message, level FROM agent_logs WHERE timestamp >= ? "
            "AND agent != 'bitcoin' ORDER BY id ASC",
            (cutoff,)
        ).fetchall()

    by_agent = {}
    skips = []
    warns = []
    errors = []
    trades = []
    for r in rows:
        a = r["agent"]
        msg = r["message"]
        # Belt and suspenders — drop any crypto-tainted line that slipped past the SQL filter
        if _is_crypto_line(a, msg):
            continue
        by_agent[a] = by_agent.get(a, 0) + 1
        if r["level"] == "WARN":
            warns.append(f"[{a}] {msg[:140]}")
        if r["level"] == "ERROR":
            errors.append(f"[{a}] {msg[:140]}")
        if "SKIP" in msg:
            skips.append(msg[:140])
        if "BUY" in msg or "SELL" in msg or "SHORT" in msg or "BRACKET" in msg or "outcome" in msg:
            trades.append(f"[{a}] {msg[:140]}")

    return {
        "hours_covered": hours_back,
        "log_lines_by_agent": by_agent,
        "skip_count": len(skips),
        "sample_skips": skips[-8:],
        "warn_count": len(warns),
        "sample_warns": warns[-3:],
        "error_count": len(errors),
        "sample_errors": errors[-3:],
        "trade_events": trades[-10:],
        "halted": is_halted(),
        "today_pnl": round(get_today_pnl(), 2),
    }


def _build_summary(activity: dict) -> str:
    """Ask the AI router to turn the raw activity dict into a short, human-readable summary.
    Uses ask_light so it gets the same date/market-clock context every other prompt sees."""
    from core.ai_router import ask_light
    system = (
        "You are Joseph's trading bot writing a brief status pulse for Telegram. "
        "SCOPE: stocks and options ONLY. The crypto agent is OFF. NEVER mention BTC, "
        "ETH, Bitcoin, Ethereum, or any crypto pair under any circumstance — not even "
        "to say 'no crypto activity'. Pretend crypto doesn't exist for this report. "
        "3-6 short lines max. Cover: what stock setups you've been looking at, anything "
        "notable you skipped and why, any setups you almost took (long OR short), current P&L. "
        "Be direct, no hedging, no 'as an AI'. Use plain text, no markdown headers. "
        "If there's nothing interesting (just routine stock holds), say so honestly in one line."
    )
    user = "Raw activity from the last 2 hours:\n" + json.dumps(activity, indent=2, default=str)
    try:
        return ask_light(system, user, max_tokens=300, temperature=0.4)
    except Exception as e:
        return f"(narration generator failed: {e}) — raw stats: scanned {sum(activity['log_lines_by_agent'].values())} events, {activity['skip_count']} skips, {activity['error_count']} errors, P&L ${activity['today_pnl']:+.2f}"


def run_loop():
    init_db()
    log(AGENT, f"Narration agent started — bi-hourly status pulses to Telegram")
    # Sleep before the first pulse so we have data to summarize
    time.sleep(INTERVAL_SECONDS)
    while True:
        try:
            activity = _gather_recent_activity(hours_back=2)
            summary = _build_summary(activity)
            alerts.periodic_summary(summary)
            log(AGENT, "Sent bi-hourly status pulse")
        except Exception as e:
            log(AGENT, f"Narration cycle failed: {e}", "ERROR")
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    run_loop()
