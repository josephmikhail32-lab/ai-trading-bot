import requests
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


def _send(message: str, parse_mode: str = "Markdown") -> bool:
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        return False
    try:
        url = TELEGRAM_API.format(token=config.TELEGRAM_BOT_TOKEN)
        resp = requests.post(url, json={
            "chat_id": config.TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": parse_mode,
        }, timeout=10)
        return resp.status_code == 200
    except Exception:
        return False


def trade_entry(agent: str, ticker: str, action: str, qty: float, price: float):
    emoji = "BUY" if action.upper() == "BUY" else "SELL"
    _send(
        f"*{emoji} | {agent.upper()} AGENT*\n"
        f"Ticker: `{ticker}`\n"
        f"Qty: {qty} @ ${price:.2f}"
    )


def trade_exit(agent: str, ticker: str, qty: float, price: float, pnl: float):
    sign = "+" if pnl >= 0 else ""
    _send(
        f"*EXIT | {agent.upper()} AGENT*\n"
        f"Ticker: `{ticker}`\n"
        f"Qty: {qty} @ ${price:.2f}\n"
        f"PnL: `{sign}${pnl:.2f}`"
    )


def halt_alert(reason: str):
    _send(f"*HALT — ALL AGENTS STOPPED*\nReason: {reason}")


def daily_summary(agent_pnl: dict, total_pnl: float, btc_pnl: float):
    lines = ["*DAILY SUMMARY*"]
    for agent, pnl in agent_pnl.items():
        sign = "+" if pnl >= 0 else ""
        lines.append(f"{agent}: `{sign}${pnl:.2f}`")
    sign = "+" if total_pnl >= 0 else ""
    lines.append(f"\nTotal: `{sign}${total_pnl:.2f}`")
    if btc_pnl != 0:
        bsign = "+" if btc_pnl >= 0 else ""
        lines.append(f"BTC paper: `{bsign}${btc_pnl:.2f}`")
    _send("\n".join(lines))


def btc_signal(action: str, price: float, confidence: float, reason: str):
    if action == "hold":
        return
    _send(
        f"*BTC SIGNAL — {action.upper()}*\n"
        f"Price: `${price:,.2f}`\n"
        f"Confidence: {confidence:.0%}\n"
        f"_{reason}_"
    )


def agent_started(agent: str):
    _send(f"*{agent.upper()} AGENT STARTED*")


def system_online():
    _send(
        "*TRADING SYSTEM ONLINE*\n"
        f"Paper mode: {'YES' if config.PAPER_MODE else 'LIVE'}\n"
        "All agents running."
    )


def observation(msg: str):
    """Notable thing the bot noticed — near-miss setups, strong confluence,
    strategy paused, etc. Lower-priority than trade alerts."""
    _send(f"*Observation*\n_{msg}_")


def periodic_summary(text: str):
    """Bi-hourly 'what I've been looking at' summary."""
    _send(f"*Status pulse*\n{text}")
