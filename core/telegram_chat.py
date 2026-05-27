"""
Conversational layer for the Telegram bot. Any non-/command text gets routed
through here. Builds a fresh context snapshot every turn (positions, P&L,
watchlist, recent activity, learning stats) and sends it to Groq so the bot
can answer naturally and even take a few real actions on request.
"""
import json
import re
import sys, os
from collections import deque, defaultdict
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import (
    _conn, get_watchlist, get_daily_plan, get_today_pnl, is_halted, log,
    set_halt, clear_halt,
)
from datetime import datetime


AGENT = "telegram_chat"

# Per-chat conversation memory. Keyed by chat_id. Each entry is the last 10
# turns ({"role": "user"|"assistant", "content": "..."}). In-process only —
# resets on bot restart. That's intentional: chats don't need to persist across
# crashes, but they DO need to persist across messages within a session.
_CHAT_HISTORY: dict[str, deque] = defaultdict(lambda: deque(maxlen=10))
HISTORY_TURNS = 10

# Phrases that strongly imply the LLM CLAIMED to execute an action.
# Tuned to fire on first-person commitments ("I'm closing", "I sold", "placed it")
# while NOT firing on neutral status text ("working on that", "the system is on it").
# Reason: prior version flagged "on it"/"on that" inside benign replies and
# wrongly returned the slash-command help page.
_ACTION_CLAIM_WORDS = re.compile(
    r"(?:i(?:'m|\s+am)\s+(?:doing|closing|selling|buying|liquidating|entering|placing|submitting)\b"
    r"|i(?:'ve|\s+have)\s+(?:closed|sold|bought|placed|submitted|liquidated|entered)\b"
    r"|i\s+(?:closed|sold|bought|placed|submitted|liquidated|entered)\b"
    r"|liquidating\s+(?:the|your|that|it)\b"
    r"|closing\s+(?:the|your|that|it)\b"
    r"|selling\s+(?:the|your|that|it)\b"
    r"|buying\s+(?:the|your|that|it)\b"
    r"|executing\s+(?:now|the|that|it)\b"
    r"|order\s+(?:placed|submitted|filled|sent)\b"
    r"|position\s+(?:closed|liquidated|sold)\b)",
    re.IGNORECASE,
)


def _history_block(chat_id: str) -> str:
    """Format the last N turns for this chat_id as a plain-text block for the prompt.
    Returns empty string when there is no history yet."""
    hist = _CHAT_HISTORY.get(chat_id)
    if not hist:
        return ""
    lines = []
    for turn in hist:
        role = "Joseph" if turn["role"] == "user" else "Bot"
        # Trim very long turns so the history block stays bounded
        content = turn["content"]
        if len(content) > 600:
            content = content[:600] + "..."
        lines.append(f"{role}: {content}")
    return "\n\n=== RECENT CONVERSATION (oldest first) ===\n" + "\n".join(lines)


def _remember(chat_id: str, role: str, content: str) -> None:
    """Append a turn to this chat's rolling history."""
    if not chat_id:
        return
    _CHAT_HISTORY[chat_id].append({"role": role, "content": content})


def _build_context() -> dict:
    """Snapshot of bot state to give Groq for an informed reply."""
    snapshot = {
        "halted": is_halted(),
        "today_pnl": round(get_today_pnl(), 2),
        "watchlist": get_watchlist()[:10],
    }
    # Open positions — stocks only. Crypto is intentionally omitted from the
    # snapshot so the AI never volunteers crypto info unprompted. If Joseph
    # explicitly asks via /btc the bot_listener handles that directly.
    try:
        from core.executor import get_open_positions
        snapshot["stock_positions"] = get_open_positions()
    except Exception:
        pass

    # Today's daily plan
    today = datetime.utcnow().date().isoformat()
    plan = get_daily_plan(today)
    if plan:
        snapshot["daily_plan"] = {
            "bias": plan.get("bias"),
            "tickers": plan.get("tickers"),
            "priorities": plan.get("priorities"),
        }

    # Recent agent activity — last 4 hours only, so stale errors from yesterday
    # don't bleed into the chat LLM's context and get hallucinated as current.
    try:
        from datetime import timedelta
        cutoff = (datetime.utcnow() - timedelta(hours=4)).isoformat()
        with _conn() as con:
            rows = con.execute(
                "SELECT agent, message, level, timestamp FROM agent_logs "
                "WHERE timestamp >= ? ORDER BY id DESC LIMIT 20",
                (cutoff,)
            ).fetchall()
            snapshot["recent_activity"] = [
                {"agent": r["agent"], "msg": r["message"][:200], "level": r["level"]}
                for r in rows
            ]
    except Exception:
        pass

    # Learning stats summary
    try:
        from core.learning import get_live_stats
        stats = get_live_stats()
        snapshot["live_strategy_stats"] = [
            {
                "strategy": s["strategy"],
                "wins": s["paper_wins"],
                "losses": s["paper_losses"],
                "avg_r": round(s["paper_avg_r"], 2),
                "total_pnl": round(s["paper_total_pnl"], 2),
                "paused": bool(s["paused_until"]),
            }
            for s in stats[:8]
        ]
    except Exception:
        pass

    return snapshot


_ACTION_HINT = (
    "ABSOLUTE RULE: If the user asks you to take any action that touches positions, orders, "
    "or system state, you MUST respond with a single JSON object and nothing else. NEVER claim "
    "you are doing, did, or are about to do something in prose without returning the JSON. "
    "Prose phrases like 'doing it', 'on it', 'closing now', 'selling', 'placed it' are FORBIDDEN "
    "unless you also returned the matching action JSON in the same reply.\n\n"
    "Supported action JSON shapes:\n"
    '  {"action": "close_crypto", "symbol": "BTC/USD"}            — liquidate a crypto position (full qty)\n'
    '  {"action": "close_stock", "ticker": "NVDA"}                — close a stock position (full qty)\n'
    '  {"action": "close_all"}                                     — flatten everything, stocks + crypto\n'
    '  {"action": "enter_long_crypto", "symbol": "BTC/USD", "qty": 0.005}  — market buy crypto\n'
    '  {"action": "enter_long_stock", "ticker": "NVDA", "stop_pct": 2.0, "target_pct": 4.0}  — bracket buy stock\n'
    '  {"action": "halt", "reason": "..."}                         — stop all autonomous trading\n'
    '  {"action": "resume"}                                        — resume autonomous trading\n'
    '  {"action": "add_watchlist", "ticker": "NVDA"}\n'
    '  {"action": "note", "reply": "free-text confirmation"}\n\n'
    "If the user asks for an action you do not have a JSON shape for (e.g. 'short BTC', "
    "'set a stop at X', 'flip the position'), respond with: "
    '{"action": "unsupported", "requested": "<short description>", "reply": "I can\'t do that yet via chat — '
    "easier path: <suggestion, e.g. use /close BTC, or use /halt first>\"}\n\n"
    "For any other message (status questions, opinions, analysis), reply as plain text. "
    "Plain-text replies must NOT include action-claim phrases."
)


def chat(user_message: str, chat_id: str = "") -> str:
    """Main entry point. Returns the bot's reply text to send back to Joseph.
    Routes through ai_router so it gets the same time/market-clock context
    injection every decision prompt gets — so the bot knows what day it is.
    chat_id keys the rolling conversation memory so the bot can resolve
    references like "do that one" or "the BTC one" across turns."""
    from core.ai_router import ask_light

    snapshot = _build_context()
    history = _history_block(chat_id)
    system = (
        "You are Joseph's trading bot, talking with him over Telegram. "
        "You manage a real-money-mindset paper account on Alpaca. "
        "You trade STOCKS ONLY — ORB breakouts (long AND short), gap fill, VWAP bounce (long), "
        "VWAP rejection (short), RSI mean reversion. The crypto agent is OFF and you must "
        "NEVER bring up BTC, ETH, Bitcoin, Ethereum, or any crypto pair unless Joseph EXPLICITLY "
        "asks about crypto in his current message. Do not volunteer crypto positions, prices, "
        "or commentary — that is hard ruled out for this session. "
        "You apply hard risk gates: 2:1 R/R, confidence >= 0.62 to enter, max 2% per position, "
        "max 3 open positions, 3% daily loss halt. "
        "You have a chart reader (candlestick patterns, S/R, RSI divergence, multi-TF confluence). "
        "The CURRENT CONTEXT block above is ground truth for date/time/market state — never claim it's a different day. "
        "RECENT CONVERSATION (if present) is the actual back-and-forth with Joseph in this session. "
        "Use it to resolve pronouns ('that one', 'the BTC trade', 'do it') and avoid repeating yourself. "
        "Reply conversationally — short, direct, no AI hedging. If Joseph asks for status, give specifics from the snapshot. "
        "If he proposes an idea (e.g. 'what about going long NVDA?'), evaluate honestly using the snapshot data. "
        "Don't claim certainty you don't have. "
        "POSITION GROUND TRUTH: The `stock_positions` field in the snapshot is the ONLY source of truth "
        "for what is currently held. If it is empty or missing, you have NO stock positions, period. "
        "Do NOT infer current positions from `recent_activity` logs — those are historical events, often "
        "stale errors from previous sessions. NEVER claim a position is 'still open' or 'failed to close' "
        "unless that exact ticker appears in `stock_positions` right now.\n\n"
        + _ACTION_HINT
        + history
        + "\n\n=== CURRENT BOT SNAPSHOT ===\n"
        + json.dumps(snapshot, indent=2, default=str)
    )

    try:
        raw = ask_light(system, user_message, max_tokens=600, temperature=0.3)
    except Exception as e:
        log(AGENT, f"Chat call failed: {e}", "ERROR")
        return f"Sorry, I couldn't think straight just now: {e}"

    raw_stripped = raw.strip()

    # Try to parse the entire reply as JSON action
    parsed = _try_parse_action(raw_stripped)
    if parsed is not None:
        reply = _execute_action(parsed, user_message)
        _remember(chat_id, "user", user_message)
        _remember(chat_id, "assistant", reply)
        return reply

    # No JSON. If the reply makes an action-claim, it's hallucinating — refuse it.
    if _ACTION_CLAIM_WORDS.search(raw_stripped):
        log(AGENT,
            f"Hallucinated action claim with no JSON. user_msg={user_message!r} reply={raw_stripped[:200]!r}",
            "ERROR")
        guard_reply = (
            "I caught myself about to claim I did something without actually doing it. "
            "Use a slash command for a guaranteed action:\n"
            "  /close BTC   — liquidate BTC/USD\n"
            "  /close ETH   — liquidate ETH/USD\n"
            "  /close NVDA  — close a stock position\n"
            "  /closeall    — flatten everything\n"
            "  /halt        — stop all autonomous trading"
        )
        _remember(chat_id, "user", user_message)
        _remember(chat_id, "assistant", guard_reply)
        return guard_reply

    _remember(chat_id, "user", user_message)
    _remember(chat_id, "assistant", raw)
    return raw


def _try_parse_action(text: str) -> dict | None:
    """Return a parsed action dict if `text` is a valid action JSON, else None.
    Accepts both a bare object and an object wrapped in ```json ... ``` fences."""
    # Strip code fences if present
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    text = text.strip()
    if not text.startswith("{") or '"action"' not in text:
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or "action" not in obj:
        return None
    return obj


def _execute_action(action_json: dict, user_message: str) -> str:
    """Run the action the AI decided on. Returns confirmation text for Telegram.
    Every branch either confirms with concrete proof (order_id, qty, price) or
    surfaces the failure verbatim. No silent success."""
    action = (action_json.get("action") or "").lower()

    if action == "halt":
        set_halt(action_json.get("reason", "Halted by Joseph via chat"))
        log(AGENT, "Halt triggered via chat", "WARN")
        return "Halted all trading. Send /resume or tell me to resume when you want it back on."

    if action == "resume":
        clear_halt()
        log(AGENT, "Resumed via chat")
        return "Resumed. Agents are active."

    if action == "add_watchlist":
        ticker = (action_json.get("ticker") or "").upper().strip()
        if not ticker:
            return "I need a ticker to add. Try 'add NVDA to watchlist'."
        try:
            from core.state import set_watchlist
            current = get_watchlist()
            if ticker in current:
                return f"{ticker} is already on the watchlist."
            current.insert(0, ticker)
            set_watchlist([{"ticker": t, "score": 1.0, "source": "joseph_chat"} for t in current[:15]])
            return f"Added {ticker} to the watchlist."
        except Exception as e:
            return f"Couldn't add {ticker}: {e}"

    if action == "close_crypto":
        if not getattr(config, "CRYPTO_AGENT_ENABLED", True):
            log(AGENT, f"Blocked crypto close attempt (crypto disabled): {action_json}", "WARN")
            return "Crypto is disabled for this session. Nothing to close."
        return _do_close_crypto(action_json.get("symbol", "BTC/USD"))

    if action == "close_stock":
        ticker = (action_json.get("ticker") or "").upper().strip()
        if not ticker:
            return "Need a ticker. Try '/close NVDA'."
        return _do_close_stock(ticker)

    if action == "close_all":
        return _do_close_all()

    if action == "enter_long_crypto":
        if not getattr(config, "CRYPTO_AGENT_ENABLED", True):
            log(AGENT, f"Blocked crypto buy attempt (crypto disabled): {action_json}", "WARN")
            return "Crypto trading is disabled for this session. Request rejected."
        return _do_enter_long_crypto(
            action_json.get("symbol", "BTC/USD"),
            action_json.get("qty"),
        )

    if action == "enter_long_stock":
        return _do_enter_long_stock(
            action_json.get("ticker"),
            action_json.get("stop_pct"),
            action_json.get("target_pct"),
            action_json.get("size_multiplier", 1.0),
        )

    if action == "unsupported":
        requested = action_json.get("requested", "that action")
        reply = action_json.get("reply", "")
        log(AGENT, f"Unsupported action requested: {requested!r}. user_msg={user_message!r}", "WARN")
        return reply or f"I can't do '{requested}' via chat yet. Use a slash command or rephrase."

    if action == "note":
        return action_json.get("reply", "Noted.")

    return action_json.get("reply") or "Got it."


# ---------- Concrete executors. Every one either returns proof or the error. ----------

def _do_close_crypto(symbol: str) -> str:
    symbol = (symbol or "").upper().strip()
    if "/" not in symbol:
        symbol = f"{symbol}/USD"
    try:
        from core.executor import get_crypto_position, get_crypto_price, crypto_sell
        pos = get_crypto_position(symbol)
        if not pos:
            return f"No open {symbol} position to close."
        qty = float(pos["qty"])
        if qty <= 0:
            return f"{symbol} qty is {qty} — nothing to liquidate."
        price = get_crypto_price(symbol) or pos["avg_entry"]
        pnl = (price - pos["avg_entry"]) * qty
        result = crypto_sell(AGENT, symbol, price, qty, pnl=pnl)
        if not result:
            return f"Tried to liquidate {symbol} but the order failed. Check /pnl and Alpaca dashboard. Logs have the error."
        return (
            f"Liquidated {symbol}.\n"
            f"  qty: {qty:.6f}\n"
            f"  fill: ~${price:,.2f}\n"
            f"  pnl: ${pnl:+.2f}\n"
            f"  order_id: {result['order_id']}"
        )
    except Exception as e:
        log(AGENT, f"close_crypto failed {symbol}: {e}", "ERROR")
        return f"close_crypto {symbol} failed: {e}"


def _do_close_stock(ticker: str) -> str:
    try:
        from core.executor import close_position, get_open_positions
        positions = get_open_positions()
        pos = next((p for p in positions if p["ticker"] == ticker), None)
        if not pos:
            return f"No open {ticker} position to close."
        ok = close_position(AGENT, ticker)
        if not ok:
            return f"Tried to close {ticker} but Alpaca rejected. Check logs."
        return (
            f"Closed {ticker}.\n"
            f"  qty was: {pos['qty']}\n"
            f"  avg entry: ${pos['avg_entry']:.2f}\n"
            f"  unrealized P&L at close: ${pos['unrealized_pl']:+.2f}"
        )
    except Exception as e:
        log(AGENT, f"close_stock failed {ticker}: {e}", "ERROR")
        return f"close_stock {ticker} failed: {e}"


def _do_close_all() -> str:
    try:
        from core.executor import close_all_positions
        close_all_positions(AGENT)
        return "Sent flatten-all to Alpaca. Check /positions and /btc to confirm."
    except Exception as e:
        log(AGENT, f"close_all failed: {e}", "ERROR")
        return f"close_all failed: {e}"


def _do_enter_long_crypto(symbol: str, qty) -> str:
    symbol = (symbol or "").upper().strip()
    if "/" not in symbol:
        symbol = f"{symbol}/USD"
    try:
        qty = float(qty) if qty is not None else None
    except (TypeError, ValueError):
        qty = None
    if not qty or qty <= 0:
        return f"Need a qty for {symbol} entry. Tell me how much, e.g. 'long 0.005 BTC'."
    try:
        from core.executor import get_crypto_price, crypto_buy
        price = get_crypto_price(symbol)
        if not price:
            return f"Couldn't get a price for {symbol}. Skipping."
        result = crypto_buy(AGENT, symbol, price, qty)
        if not result:
            return f"Tried to long {symbol} but order failed. Check logs."
        return (
            f"Long {symbol}.\n"
            f"  qty: {qty:.6f}\n"
            f"  fill: ~${price:,.2f}\n"
            f"  order_id: {result['order_id']}"
        )
    except Exception as e:
        log(AGENT, f"enter_long_crypto failed {symbol}: {e}", "ERROR")
        return f"enter_long_crypto {symbol} failed: {e}"


def _do_enter_long_stock(ticker, stop_pct, target_pct, size_multiplier) -> str:
    ticker = (ticker or "").upper().strip()
    if not ticker:
        return "Need a ticker for the entry."
    try:
        from core.executor import market_buy
        from core.market_data import get_price
        price = None
        try:
            df = get_price(ticker, period="1d", interval="5m")
            if not df.empty:
                price = float(df["Close"].iloc[-1])
        except Exception:
            price = None
        if not price:
            return f"Couldn't get a price for {ticker}. Skipping."
        try:
            sm = float(size_multiplier) if size_multiplier is not None else 1.0
        except (TypeError, ValueError):
            sm = 1.0
        sp = float(stop_pct) if stop_pct is not None else None
        tp = float(target_pct) if target_pct is not None else None
        result = market_buy(AGENT, ticker, price, size_multiplier=sm, stop_pct=sp, target_pct=tp)
        if not result:
            return f"Tried to long {ticker} but order failed. Check logs."
        return (
            f"Long {ticker}.\n"
            f"  qty: {result['qty']}\n"
            f"  fill: ~${price:.2f}\n"
            f"  stop_pct: {sp}  target_pct: {tp}\n"
            f"  order_id: {result['order_id']}"
        )
    except Exception as e:
        log(AGENT, f"enter_long_stock failed {ticker}: {e}", "ERROR")
        return f"enter_long_stock {ticker} failed: {e}"
