import time
import requests
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import (
    get_watchlist, get_daily_plan, get_today_pnl,
    get_btc_position, get_strategy_scores, is_halted,
    set_halt, clear_halt, log
)
from datetime import datetime

AGENT = "bot_listener"
BASE = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"


def _send(text: str):
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        return
    try:
        requests.post(
            f"{BASE}/sendMessage",
            json={"chat_id": config.TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"},
            timeout=10,
        )
    except Exception:
        pass


def _get_updates(offset: int) -> list:
    try:
        resp = requests.get(
            f"{BASE}/getUpdates",
            params={"offset": offset, "timeout": 20},
            timeout=30,
        )
        return resp.json().get("result", [])
    except Exception:
        return []


def _handle(text: str, chat_id: str = ""):
    cmd = text.strip().lower().split()[0] if text.strip() else ""

    if cmd == "/status":
        halted = is_halted()
        watchlist = get_watchlist()
        pnl = get_today_pnl()
        plan = get_daily_plan(datetime.utcnow().date().isoformat())
        bias = plan["bias"] if plan else "no plan yet"
        status = "HALTED" if halted else "RUNNING"
        _send(
            f"*Trading Agent Status*\n"
            f"System: {status}\n"
            f"Today P&L: ${pnl:+.2f}\n"
            f"Market bias: {bias}\n"
            f"Watchlist: {', '.join(watchlist[:5]) if watchlist else 'not set yet'}"
        )

    elif cmd == "/pnl":
        pnl = get_today_pnl()
        _send(f"*Today's P&L*\n${pnl:+.2f}")

    elif cmd == "/watchlist":
        watchlist = get_watchlist()
        if watchlist:
            _send("*Current Watchlist*\n" + "\n".join(f"{i+1}. {t}" for i, t in enumerate(watchlist)))
        else:
            _send("Watchlist not set yet. Research agent runs every 30 min.")

    elif cmd == "/btc":
        try:
            from core.executor import get_crypto_position, get_crypto_price
            pos = get_crypto_position("BTC/USD")
            price = get_crypto_price("BTC/USD")
            if pos:
                lines = [
                    "*BTC Position (Alpaca Paper)*",
                    f"Symbol: {pos['symbol']}",
                    f"Qty: {pos['qty']:.6f} BTC",
                    f"Entry: ${pos['avg_entry']:,.2f}",
                ]
                if price:
                    lines.append(f"Current: ${price:,.2f}")
                lines.append(f"Market value: ${pos['market_value']:,.2f}")
                lines.append(f"Unrealized P&L: ${pos['unrealized_pl']:+.2f}")
                _send("\n".join(lines))
            else:
                price_str = f" (current: ${price:,.2f})" if price else ""
                _send(f"No BTC position open right now{price_str}.")
        except Exception as e:
            _send(f"Could not fetch BTC position: {e}")

    elif cmd == "/positions":
        try:
            from core.executor import get_client
            client = get_client()
            positions = client.get_all_positions()
            if positions:
                lines = ["*Open Positions*"]
                for p in positions:
                    lines.append(f"{p.symbol}: {p.qty} shares @ ${float(p.avg_entry_price):.2f} | P&L: ${float(p.unrealized_pl):+.2f}")
                _send("\n".join(lines))
            else:
                _send("No open stock positions right now.")
        except Exception as e:
            _send(f"Could not fetch positions: {e}")

    elif cmd == "/strategies":
        scores = get_strategy_scores()
        if scores:
            lines = ["*Strategy Rankings*"]
            for s in scores:
                lines.append(f"{s['strategy']}: win={s['win_rate']:.0%} avgR={s['avg_r']:.2f} dd={s['max_dd']:.1%}")
            _send("\n".join(lines))
        else:
            _send("No strategy scores yet. Backtester runs at 8 PM ET.")

    elif cmd == "/learn":
        try:
            from core.learning import get_live_stats
            stats = get_live_stats()
            if stats:
                lines = ["*Live Paper-Trade Stats (the bot's actual track record)*"]
                for s in stats:
                    total = s['paper_wins'] + s['paper_losses']
                    wr = s['paper_wins'] / total if total else 0
                    paused = " [PAUSED]" if s['paused_until'] else ""
                    lines.append(
                        f"{s['strategy']}{paused}: {s['paper_wins']}W/{s['paper_losses']}L ({wr:.0%}) "
                        f"avgR={s['paper_avg_r']:.2f} pnl=${s['paper_total_pnl']:+.2f}"
                    )
                _send("\n".join(lines))
            else:
                _send("No live paper trades yet. Stats appear after the first few entries+exits.")
        except Exception as e:
            _send(f"Could not fetch learning stats: {e}")

    elif cmd == "/lessons":
        try:
            from core.state import _conn
            with _conn() as con:
                rows = con.execute(
                    "SELECT strategy, lesson FROM lessons ORDER BY id DESC LIMIT 10"
                ).fetchall()
            if rows:
                lines = ["*Last 10 Lessons Learned*"]
                for r in rows:
                    lines.append(f"[{r['strategy']}] {r['lesson']}")
                _send("\n".join(lines))
            else:
                _send("No lessons learned yet. The bot generates a lesson each time it loses.")
        except Exception as e:
            _send(f"Could not fetch lessons: {e}")

    elif cmd == "/close":
        # /close BTC  | /close ETH  | /close NVDA
        parts = text.strip().split()
        if len(parts) < 2:
            _send("Usage: /close BTC  or  /close NVDA\nFor everything at once: /closeall")
            return
        arg = parts[1].upper().strip()
        try:
            from core.telegram_chat import _do_close_crypto, _do_close_stock
            from core.executor import get_crypto_position, get_open_positions
            # Try crypto first (BTC, ETH, SOL, etc.)
            sym = arg if "/" in arg else f"{arg}/USD"
            crypto_pos = get_crypto_position(sym)
            if crypto_pos:
                _send(_do_close_crypto(sym))
                return
            # Else treat as stock ticker
            stock_pos = next((p for p in get_open_positions() if p["ticker"] == arg), None)
            if stock_pos:
                _send(_do_close_stock(arg))
                return
            _send(f"No open position found for {arg} (checked crypto and stocks).")
        except Exception as e:
            log(AGENT, f"/close {arg} failed: {e}", "ERROR")
            _send(f"/close {arg} failed: {e}")

    elif cmd == "/closeall":
        try:
            from core.executor import close_all_positions
            close_all_positions(AGENT)
            _send("*FLATTEN SENT* Closed all stock and crypto positions on Alpaca. Verify with /positions and /btc.")
        except Exception as e:
            log(AGENT, f"/closeall failed: {e}", "ERROR")
            _send(f"/closeall failed: {e}")

    elif cmd == "/halt":
        set_halt("Manual halt via Telegram")
        log(AGENT, "System halted via Telegram command", "WARN")
        _send("*HALTED* All agents will skip trading until you send /resume.")

    elif cmd == "/resume":
        clear_halt()
        log(AGENT, "System resumed via Telegram command")
        _send("*Resumed* Agents are active again.")

    elif cmd == "/help":
        _send(
            "*Available Commands*\n"
            "/status - System status + today's P&L\n"
            "/pnl - Today's profit/loss\n"
            "/positions - Open stock positions\n"
            "/btc - BTC paper position\n"
            "/watchlist - Current ticker watchlist\n"
            "/strategies - Backtest strategy rankings\n"
            "/learn - Live paper-trade stats per strategy\n"
            "/lessons - Last 10 lessons the bot learned from losses\n"
            "/close BTC|ETH|TICKER - Liquidate one position (crypto or stock)\n"
            "/closeall - Flatten everything (stocks + crypto)\n"
            "/halt - Stop all trading immediately\n"
            "/resume - Resume after halt\n"
            "/help - Show this list"
        )
    elif not text.strip().startswith("/"):
        # Free-form message — route to conversational layer with per-chat memory
        try:
            from core.telegram_chat import chat
            reply = chat(text, chat_id=chat_id)
            _send(reply)
        except Exception as e:
            log(AGENT, f"Chat handler failed: {e}", "ERROR")
            _send(f"Sorry, couldn't process that: {e}")
    else:
        _send("Unknown command. Send /help to see all commands, or just talk to me normally.")


def run_loop():
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        log(AGENT, "Telegram not configured — bot listener disabled", "WARN")
        return

    log(AGENT, "Bot listener started — waiting for commands")
    offset = 0

    while True:
        updates = _get_updates(offset)
        for update in updates:
            offset = update["update_id"] + 1
            msg = update.get("message", {})
            chat_id = str(msg.get("chat", {}).get("id", ""))
            text = msg.get("text", "")

            if chat_id != str(config.TELEGRAM_CHAT_ID):
                continue

            if text:
                try:
                    _handle(text, chat_id=chat_id)
                except Exception as e:
                    log(AGENT, f"Error handling command '{text}': {e}", "ERROR")
        time.sleep(1)
