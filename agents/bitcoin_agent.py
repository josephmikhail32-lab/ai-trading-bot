"""
Multi-symbol crypto agent. Trades BTC and ETH (extendable) on Alpaca paper.
Each symbol gets its own learning record + Kelly sizing + lesson injection.
Runs 24/7 — this is what carries the bot through weekends.
"""
import time
import math
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import log, is_halted, init_db
from core import alerts, learning
from core.market_data import get_indicators, get_vix
from core.chart_reader import (
    detect_candlestick_pattern, detect_support_resistance,
    detect_rsi_divergence, confluence_score,
)
from core.claude_brain import evaluate_btc_signal
from core.executor import (
    get_client, get_crypto_price, crypto_buy, crypto_sell,
    get_crypto_position, account_value, list_tradable_cryptos,
    get_crypto_bars,
)

AGENT = "bitcoin"  # keep agent name for backward compat with state.db logs

# Built once at startup by _discover_symbols(). Each entry: (alpaca_sym, strategy_label)
SYMBOLS: list[tuple[str, str]] = []

# Per-symbol open trade IDs, keyed by alpaca symbol
_open_trade_ids: dict[str, int] = {}

# Per-symbol high water mark (highest price seen while position open).
# Used for the trailing stop. Reset to None when position closes.
_high_water_marks: dict[str, float] = {}


def _do_hard_exit(symbol: str, strategy: str, position: dict, price: float, reason: str) -> bool:
    """Execute a deterministic exit (stop/trail). Logs, records, alerts, clears HWM.
    Returns True if the exit fired and we should skip the rest of this cycle."""
    entry = position["avg_entry"]
    qty = position["qty"]
    pnl = (price - entry) * qty
    result = crypto_sell(AGENT, symbol, price, qty, pnl)
    if not result:
        log(AGENT, f"{symbol} HARD EXIT {reason} order FAILED — will retry next cycle", "ERROR")
        return False
    tid = _open_trade_ids.get(symbol) or learning.get_open_trade_id(symbol, strategy)
    if tid:
        outcome = learning.record_exit(tid, price, reason, stop_pct=config.CRYPTO_STOP_LOSS_PCT)
        if outcome:
            log(AGENT, f"{symbol} {reason} outcome: {outcome['outcome']} | R={outcome['r_multiple']:.2f}")
        _open_trade_ids.pop(symbol, None)
    _high_water_marks.pop(symbol, None)
    pct = (price - entry) / entry * 100
    log(AGENT, f"{symbol} HARD EXIT ({reason}) qty={qty:.6f} @ ${price:,.2f} | entry=${entry:,.2f} | {pct:+.2f}% | pnl=${pnl:+.2f}", "WARN")
    try:
        alerts.btc_signal(f"{symbol} HARD EXIT ({reason})", price, 1.0,
                           f"entry ${entry:,.2f} → exit ${price:,.2f} ({pct:+.2f}%) pnl=${pnl:+.2f}")
    except Exception:
        pass
    return True


def _check_hard_exits(symbol: str, strategy: str, position: dict, price: float) -> bool:
    """Deterministic exit check — runs BEFORE Groq each cycle. Returns True if we exited.
    Three rules, evaluated in order:
      1. Hard stop loss at -CRYPTO_STOP_LOSS_PCT from entry.
      2. Trailing stop once profit has exceeded CRYPTO_TRAIL_TRIGGER_PCT — exits if
         price falls CRYPTO_TRAIL_DISTANCE_PCT below the high water mark.
      3. (Implicit) No hard take-profit ceiling — the trail handles profit-taking."""
    entry = position["avg_entry"]
    pct = (price - entry) / entry * 100

    # 1) Hard stop loss
    if pct <= -config.CRYPTO_STOP_LOSS_PCT:
        return _do_hard_exit(symbol, strategy, position, price, "hard_stop")

    # 2) Update high water mark
    hwm = _high_water_marks.get(symbol)
    if hwm is None or price > hwm:
        _high_water_marks[symbol] = price
        hwm = price

    # 3) Trailing stop — only active once profit has cleared the trigger threshold
    hwm_gain_pct = (hwm - entry) / entry * 100
    if hwm_gain_pct >= config.CRYPTO_TRAIL_TRIGGER_PCT:
        trail_stop = hwm * (1 - config.CRYPTO_TRAIL_DISTANCE_PCT / 100)
        if price <= trail_stop:
            log(AGENT,
                f"{symbol} TRAIL HIT: price=${price:,.2f} <= trail=${trail_stop:,.2f} (hwm=${hwm:,.2f}, +{hwm_gain_pct:.2f}% from entry)",
                "WARN")
            return _do_hard_exit(symbol, strategy, position, price, "trail_stop")

    return False


def _discover_symbols():
    """Build SYMBOLS at startup from Alpaca's live tradable list.
    Indicators come from Alpaca's crypto bar endpoint, so every tradable pair works."""
    global SYMBOLS
    alpaca_syms = list_tradable_cryptos()
    SYMBOLS = [(sym, sym.split("/")[0].lower()) for sym in alpaca_syms]
    log(AGENT, f"Discovered {len(SYMBOLS)} tradable crypto pairs (all via Alpaca bars): {[s[0] for s in SYMBOLS]}")


def _safe_float(val):
    try:
        v = float(val)
        return None if math.isnan(v) else round(v, 2)
    except (TypeError, ValueError):
        return None


def _extract_indicators_and_chart(symbol: str, price: float) -> tuple[dict, "pd.DataFrame"]:
    """Pull bars from Alpaca, compute indicators, then run the chart reader.
    Returns (indicators_dict_for_groq, df_with_indicators) — df is empty if data fetch failed."""
    import pandas as pd
    df15 = get_crypto_bars(symbol, timeframe_minutes=15, days_back=5)
    if df15.empty:
        return {"price": round(price, 2), "data_quality": "no_bars"}, pd.DataFrame()

    df = get_indicators(df15)
    last = df.iloc[-1]
    indicators = {
        "price": round(price, 2),
        "rsi": _safe_float(last.get("rsi")),
        "macd": _safe_float(last.get("macd")),
        "macd_signal": _safe_float(last.get("macd_signal")),
        "bb_upper": _safe_float(last.get("bb_upper")),
        "bb_lower": _safe_float(last.get("bb_lower")),
        "vwap": _safe_float(last.get("vwap")),
        "bars_available": len(df),
    }

    # Chart structure read — same layer the stock agent uses
    try:
        candle = detect_candlestick_pattern(df)
        sr = detect_support_resistance(df, price)
        div = detect_rsi_divergence(df)

        # Hourly trend from Alpaca hourly bars (no yfinance dependency)
        df1h = get_crypto_bars(symbol, timeframe_minutes=60, days_back=5)
        hourly_trend = "unknown"
        if not df1h.empty and len(df1h) >= 20:
            close = df1h["Close"]
            sma20 = float(close.rolling(20).mean().iloc[-1])
            current = float(close.iloc[-1])
            slope = (float(close.iloc[-1]) - float(close.iloc[-5])) / float(close.iloc[-5])
            if current > sma20 and slope > 0.003:
                hourly_trend = "up"
            elif current < sma20 and slope < -0.003:
                hourly_trend = "down"
            else:
                hourly_trend = "sideways"

        # Daily trend from rolling resample of 15m bars (~5 days = enough for direction)
        daily_trend = "unknown"
        if len(df15) >= 96 * 2:  # roughly 2 days of 15m bars
            recent = df15["Close"].iloc[-96:]
            older = df15["Close"].iloc[-96 * 2:-96]
            if recent.mean() > older.mean() * 1.005:
                daily_trend = "up"
            elif recent.mean() < older.mean() * 0.995:
                daily_trend = "down"
            else:
                daily_trend = "sideways"

        conf = confluence_score(daily_trend, hourly_trend, candle["bias"], div["divergence"])

        indicators.update({
            "candle_pattern": candle["pattern"],
            "candle_bias": candle["bias"],
            "support": sr["support"],
            "resistance": sr["resistance"],
            "support_dist_pct": sr["support_dist_pct"],
            "resistance_dist_pct": sr["resistance_dist_pct"],
            "rsi_divergence": div["divergence"],
            "hourly_trend": hourly_trend,
            "daily_trend": daily_trend,
            "confluence": conf["confluence"],
            "bull_signals": conf["bull_signals"],
            "bear_signals": conf["bear_signals"],
        })
    except Exception as e:
        log(AGENT, f"Chart read failed {symbol}: {e}", "WARN")

    return indicators, df


def _calc_qty(price: float, size_mult: float, acct_val: float) -> float:
    position_dollars = acct_val * config.MAX_POSITION_PCT * max(0.1, min(1.0, size_mult))
    qty = round(position_dollars / price, 6)
    return max(qty, 0.0001)


def _process_symbol(symbol: str, strategy: str, monitor_only: bool = False):
    """Run one decision cycle for a single crypto symbol.
    monitor_only=True: only evaluate existing positions for exit. Skip entry scans entirely.
    Used during stock market hours so all token budget goes to equities."""
    if learning.is_strategy_paused(strategy):
        log(AGENT, f"{strategy.upper()} paused after recent losses — skipping", "WARN")
        return

    position = get_crypto_position(symbol)

    # During stock market hours, skip ALL non-position pairs to conserve tokens
    if monitor_only and not position:
        return

    price = get_crypto_price(symbol)
    if not price:
        log(AGENT, f"Could not fetch {symbol} price from Alpaca", "WARN")
        return

    # DETERMINISTIC EXIT CHECK — runs before Groq. If hard stop or trailing stop
    # fires, we exit immediately without burning tokens on a "should I hold?" call.
    if position:
        if _check_hard_exits(symbol, strategy, position, price):
            return  # position was just closed by hard exit; skip the rest

    indicators, _df = _extract_indicators_and_chart(symbol, price)

    # Structural skip — don't buy into strong bearish confluence
    if not position and indicators.get("confluence") == "strong_bear_confluence":
        log(AGENT, f"SKIP {symbol} — strong bearish confluence (bull={indicators.get('bull_signals')} bear={indicators.get('bear_signals')})", "WARN")
        return

    # Don't buy when resistance is right above (less than 1% upside room)
    if not position:
        rdist = indicators.get("resistance_dist_pct")
        if rdist is not None and 0 < rdist < 1.0:
            log(AGENT, f"SKIP {symbol} — resistance only {rdist:.2f}% above (no room to run)", "WARN")
            return

    # Notable: strong BULL confluence is rare — flag it even before AI evaluates
    if not position and indicators.get("confluence") == "strong_bull_confluence":
        try:
            alerts.observation(
                f"{symbol} showing strong bull confluence "
                f"(bull={indicators.get('bull_signals')} bear={indicators.get('bear_signals')}, "
                f"candle={indicators.get('candle_pattern')}, div={indicators.get('rsi_divergence')}, "
                f"hourly={indicators.get('hourly_trend')}). About to ask AI for entry call."
            )
        except Exception:
            pass

    try:
        signal = evaluate_btc_signal(price, indicators, position)
    except Exception as e:
        log(AGENT, f"Groq signal failed ({symbol}): {e}", "ERROR")
        return

    action = signal.get("action", "hold")
    confidence = signal.get("confidence", 0)
    reason = signal.get("reason", "")

    log(AGENT, f"{symbol} ${price:,.2f} | signal={action} conf={confidence:.2f} | {reason}")
    if action != "hold":
        alerts.btc_signal(f"{symbol} {action}", price, confidence, reason)

    client = get_client()
    acct_val = account_value(client)

    if action == "buy" and not position:
        size_mult = learning.kelly_fraction(strategy) if config.USE_KELLY_SIZING else 1.0
        qty = _calc_qty(price, size_mult, acct_val)
        result = crypto_buy(AGENT, symbol, price, qty)
        if not result:
            return
        vix = get_vix()
        context = {
            "rsi": indicators.get("rsi"),
            "macd": indicators.get("macd"),
            "vix": vix.get("vix"),
            "fear_level": vix.get("fear_level"),
        }
        tid = learning.record_entry(
            agent=AGENT, ticker=symbol, strategy=strategy,
            entry_price=price, qty=qty, confidence=confidence,
            reasoning=reason, context=context,
        )
        _open_trade_ids[symbol] = tid
        # Seed the high water mark at entry. The trailing stop reads from this.
        _high_water_marks[symbol] = price
        log(AGENT,
            f"{symbol} BUY {qty:.6f} @ ${price:,.2f} | size={size_mult:.2f}x | trade_id={tid} | "
            f"hard_stop=-{config.CRYPTO_STOP_LOSS_PCT}% trail_trig=+{config.CRYPTO_TRAIL_TRIGGER_PCT}% trail_dist={config.CRYPTO_TRAIL_DISTANCE_PCT}%")

    elif action == "sell" and position:
        entry = position["avg_entry"]
        qty = position["qty"]
        pnl = (price - entry) * qty
        result = crypto_sell(AGENT, symbol, price, qty, pnl)
        if not result:
            return
        tid = _open_trade_ids.get(symbol)
        if tid is None:
            tid = learning.get_open_trade_id(symbol, strategy)
        if tid:
            outcome = learning.record_exit(tid, price, "ai_signal", stop_pct=config.CRYPTO_STOP_LOSS_PCT)
            if outcome:
                log(AGENT, f"{symbol} outcome: {outcome['outcome']} | R={outcome['r_multiple']:.2f}")
            _open_trade_ids.pop(symbol, None)
        _high_water_marks.pop(symbol, None)
        log(AGENT, f"{symbol} SELL {qty:.6f} @ ${price:,.2f} | pnl=${pnl:+.2f}")


def run_once():
    if is_halted():
        return

    # If US stock market is OPEN, switch to monitor-only mode.
    # The market_agent + options_agent get the full token budget for stocks/options.
    # We still protect any open BTC/ETH positions but skip new-entry scans.
    from core.time_context import current_context
    ctx = current_context()
    monitor_only = ctx.get("market_open") is True
    if monitor_only:
        log(AGENT, "Stock market is OPEN — crypto in monitor-only mode (positions tracked, no new scans)")

    for symbol, strategy in SYMBOLS:
        try:
            _process_symbol(symbol, strategy, monitor_only=monitor_only)
        except Exception as e:
            log(AGENT, f"{symbol} cycle error: {e}", "ERROR")


def _hydrate_open_trades():
    """Restore _open_trade_ids and seed _high_water_marks for any crypto positions
    still open on Alpaca. After restart, the trailing stop will track from current
    price upward — earlier highs from before the restart are lost but that's safe
    (trail will only fire once price falls below the post-restart high water)."""
    for symbol, strategy in SYMBOLS:
        pos = get_crypto_position(symbol)
        if not pos:
            continue
        tid = learning.get_open_trade_id(symbol, strategy)
        if tid:
            _open_trade_ids[symbol] = tid
            log(AGENT, f"Rehydrated open {symbol} trade #{tid} (broker qty={pos['qty']:.6f})")
        else:
            log(AGENT, f"{symbol} position exists on Alpaca but no DB record — will track exit without learning entry", "WARN")
        # Seed HWM at the larger of current price or avg entry. Using current price
        # means the trail won't fire instantly on a paper loss situation.
        current = get_crypto_price(symbol) or pos["avg_entry"]
        _high_water_marks[symbol] = max(current, pos["avg_entry"])


def run_loop():
    init_db()
    # Safety net: even if run_all.py somehow spawns us, exit cleanly when disabled.
    if not getattr(config, "CRYPTO_AGENT_ENABLED", True):
        log(AGENT, "CRYPTO_AGENT_ENABLED is False — crypto agent will not run this session", "WARN")
        # Idle forever so the watchdog doesn't burn cycles restarting us.
        while True:
            time.sleep(3600)
    _discover_symbols()
    _hydrate_open_trades()
    syms = ", ".join(s[0] for s in SYMBOLS)
    log(AGENT, f"Crypto agent started — trading {len(SYMBOLS)} pairs ({syms}) on Alpaca every {config.BTC_CHECK_INTERVAL_MIN} min")
    while True:
        try:
            run_once()
        except Exception as e:
            log(AGENT, f"Unhandled error: {e}", "ERROR")
        time.sleep(config.BTC_CHECK_INTERVAL_MIN * 60)


if __name__ == "__main__":
    run_loop()
