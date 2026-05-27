import threading
import sys
import time
import argparse
import os
sys.path.insert(0, os.path.dirname(__file__))

from core.state import init_db, log, clear_halt
from core import alerts
import config

_ALL_AGENTS = {
    "research": "agents.research_agent",
    "bitcoin": "agents.bitcoin_agent",
    "market": "agents.market_agent",
    "options": "agents.options_agent",
    "bot_listener": "core.bot_listener",
    "narration": "agents.narration_agent",
    "journal": "agents.journal_agent",
}

# Filter out disabled agents. Crypto can be killed via config.CRYPTO_AGENT_ENABLED
# to conserve AI token budget for equities at the US open.
AGENTS = {
    name: mod for name, mod in _ALL_AGENTS.items()
    if not (name == "bitcoin" and not getattr(config, "CRYPTO_AGENT_ENABLED", True))
}

_threads: dict[str, threading.Thread] = {}
_restart_counts: dict[str, int] = {}


def _import_loop(module_path: str, agent_name: str):
    """Run the agent's loop with auto-recovery — if it crashes, log and re-enter the loop."""
    import importlib
    while True:
        try:
            mod = importlib.import_module(module_path)
            mod.run_loop()
            log("watchdog", f"{agent_name} run_loop returned cleanly — restarting in 30s", "WARN")
        except Exception as e:
            log("watchdog", f"{agent_name} crashed: {e} — restarting in 30s", "ERROR")
        time.sleep(30)


def _spawn(name: str, module: str):
    t = threading.Thread(target=_import_loop, args=(module, name), name=name, daemon=True)
    t.start()
    _threads[name] = t
    _restart_counts[name] = _restart_counts.get(name, 0)
    log("run_all", f"Started {name} agent thread")


def run_test():
    init_db()
    print("\n=== TRADING AGENT — TEST MODE ===\n")
    print(f"Paper mode: {config.PAPER_MODE}")
    print(f"Alpaca key set: {'YES' if config.ALPACA_KEY else 'NO — set ALPACA_KEY in .env'}")
    print(f"Groq key set: {'YES' if config.GROQ_API_KEY else 'NO — set GROQ_API_KEY in .env'}")
    print(f"Telegram set: {'YES' if config.TELEGRAM_BOT_TOKEN else 'NO — optional, alerts disabled'}")
    print(f"FRED key set: {'YES' if config.FRED_API_KEY else 'NO — optional, macro layer disabled'}")
    print(f"DB path: {config.DB_PATH}")
    print(f"Min confidence: {config.MIN_CONFIDENCE} (calibrated: {config.USE_CALIBRATED_CONFIDENCE})")
    print(f"Kelly sizing: {config.USE_KELLY_SIZING}")
    print(f"Lessons injection: {config.INJECT_LESSONS}")

    try:
        from core.executor import get_client
        client = get_client()
        acct = client.get_account()
        print(f"Alpaca paper account: ${float(acct.portfolio_value):,.2f} portfolio value")
    except Exception as e:
        print(f"Alpaca connection failed: {e}")

    log("run_all", "Test mode — all systems initialized")
    print("\n=== TEST COMPLETE — run without --test to start all agents ===\n")


def run_all():
    init_db()
    clear_halt()
    log("run_all", "Starting all agents")

    from scheduler import build_scheduler
    scheduler = build_scheduler()
    scheduler.start()

    for name, module in AGENTS.items():
        _spawn(name, module)
        time.sleep(1)

    alerts.system_online()
    print("\n=== ALL AGENTS RUNNING ===")
    print("Ctrl+C to stop\n")

    try:
        while True:
            # Watchdog: respawn any dead agent threads
            for name, module in AGENTS.items():
                t = _threads.get(name)
                if t is None or not t.is_alive():
                    _restart_counts[name] = _restart_counts.get(name, 0) + 1
                    log("watchdog", f"{name} thread dead — respawning (restart #{_restart_counts[name]})", "WARN")
                    _spawn(name, module)
                    try:
                        alerts.halt_alert(f"Watchdog restarted {name} agent (#{_restart_counts[name]})")
                    except Exception:
                        pass
            time.sleep(30)
    except KeyboardInterrupt:
        print("\nShutting down...")
        scheduler.shutdown(wait=False)
        log("run_all", "Shutdown by user")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="Run connection tests only")
    args = parser.parse_args()

    if args.test:
        run_test()
    else:
        run_all()
