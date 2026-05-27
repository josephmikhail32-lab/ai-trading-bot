import time
from datetime import datetime
import pytz
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import json
import config
from core.state import log, get_daily_plan, get_strategy_scores, is_halted, init_db
from core import alerts as _alerts
from core.market_data import get_price, get_daily, get_indicators, get_opening_range, get_vix
from core.market_context import build_market_context
from core.chart_reader import read_chart
from core.claude_brain import evaluate_trade_entry
from core.executor import (
    get_client, market_buy, market_short, close_position,
    get_open_positions, account_value
)
from core.state import log_trade
from core import learning

AGENT = "market"
ET = pytz.timezone(config.MARKET_TZ)

# In-memory cache, but the SOURCE OF TRUTH is state.db trade_outcomes table.
# This dict is rehydrated from the DB on startup so trades survive crashes.
TRACKED_POSITIONS: dict[str, dict] = {}

# AI verdict cache. Keyed by (ticker, strategy). Each entry: {t, price, signal}.
# Skips re-asking the AI for the same setup within AI_CACHE_TTL_SEC unless
# price has drifted more than AI_CACHE_PRICE_DRIFT_PCT. This is the single
# biggest token saver — the same ORB on AMD doesn't need 60 AI verdicts per hour.
_AI_CACHE: dict[tuple, dict] = {}
AI_CACHE_TTL_SEC = 300          # 5 minutes
AI_CACHE_PRICE_DRIFT_PCT = 0.5  # invalidate cache if price moved more than this


def _hydrate_from_db():
    """On agent startup, restore TRACKED_POSITIONS from any open trades in state.db.
    This is how the bot survives crashes without losing positions."""
    open_trades = learning.get_all_open_trades(AGENT)
    if not open_trades:
        return
    broker_positions = {p["ticker"]: p for p in get_open_positions()}
    for t in open_trades:
        ticker = t["ticker"]
        if ticker not in broker_positions:
            # Trade in DB but no matching broker position — orphan from a crashed bracket fill
            log(AGENT, f"Orphan open trade {ticker} #{t['id']} — no broker position. Reconciling.", "WARN")
            learning.reconcile_orphan(t["id"], t["entry_price"], "broker_no_match")
            continue
        ctx = json.loads(t["context_json"]) if t["context_json"] else {}
        TRACKED_POSITIONS[ticker] = {
            "trade_id": t["id"],
            "entry": t["entry_price"],
            "qty": t["qty"],
            "stop_pct": ctx.get("stop_pct", 1.5),
            "target_pct": ctx.get("target_pct", 3.0),
            "strategy": t["strategy"],
            "confidence": t["entry_confidence"],
        }
        log(AGENT, f"Rehydrated open trade {ticker} #{t['id']} entry=${t['entry_price']:.2f}")


def _market_is_open() -> bool:
    # Cheap weekend short-circuit before hitting Alpaca
    from core.time_context import equity_market_should_act
    if not equity_market_should_act():
        return False
    try:
        client = get_client()
        clock = client.get_clock()
        return clock.is_open
    except Exception:
        return False


def _near_close() -> bool:
    now_et = datetime.now(ET)
    cutoff = now_et.replace(hour=15, minute=55, second=0, microsecond=0)
    return now_et >= cutoff


def _pick_strategy(scores: list[dict]) -> str:
    for s in scores:
        if not learning.is_strategy_paused(s["strategy"]):
            return s["strategy"]
    return "orb"


def _daily_trend(ticker: str) -> dict:
    """Multi-timeframe filter: don't buy when daily is clearly bearish."""
    try:
        daily = get_daily(ticker, period="60d")
        if len(daily) < 21:
            return {"trend": "unknown", "sma20_above": None}
        close = daily["Close"]
        sma20 = float(close.rolling(20).mean().iloc[-1])
        current = float(close.iloc[-1])
        sma20_above = current > sma20
        slope = (float(close.iloc[-1]) - float(close.iloc[-5])) / float(close.iloc[-5])
        if sma20_above and slope > 0.005:
            return {"trend": "up", "sma20_above": True}
        if not sma20_above and slope < -0.005:
            return {"trend": "down", "sma20_above": False}
        return {"trend": "sideways", "sma20_above": sma20_above}
    except Exception:
        return {"trend": "unknown", "sma20_above": None}


def _volume_surge(df) -> bool:
    """True if current bar volume is at least 0.7x the recent 20-bar average.
    Used to be 1.5x → 1.3x → 1.0x — each step still over-rejected on slow days.
    Dropped to 0.7x: only block bars where volume has genuinely collapsed (a real
    "nobody's here" signal). Chart reader, R/R, and AI confidence still gate.
    Letting setups reach the AI is more valuable than perfect volume confirmation."""
    try:
        if len(df) < 21:
            return False
        recent_avg = float(df["Volume"].iloc[-21:-1].mean())
        current = float(df["Volume"].iloc[-1])
        return current >= recent_avg * 0.7
    except Exception:
        return False


def _market_context() -> dict:
    now_et = datetime.now(ET)
    vix = get_vix()
    return {
        "time": now_et.strftime("%H:%M"),
        "hour": now_et.hour,
        "vix": vix.get("vix"),
        "fear_level": vix.get("fear_level"),
    }


def _enter_trade(ticker: str, strategy: str, current_price: float, indicators: dict,
                  bias: str, acct_val: float, extra_context: dict = None,
                  df_with_indicators=None, side: str = "long"):
    """side: 'long' or 'short'. Short uses market_short with inverted bracket.
    Each side has its own structural gates — strong bull confluence kills shorts,
    strong bear confluence kills longs. Tight support/resistance walls also."""
    if ticker in TRACKED_POSITIONS:
        return

    # Multi-timeframe gate — flipped per side
    trend = _daily_trend(ticker)
    indicators["daily_trend"] = trend["trend"]
    indicators["side"] = side
    if side == "long" and trend["trend"] == "down" and indicators.get("breakout_above"):
        log(AGENT, f"SKIP {ticker} ORB long against daily downtrend", "WARN")
        return
    if side == "short" and trend["trend"] == "up" and indicators.get("breakout_below"):
        log(AGENT, f"SKIP {ticker} ORB short against daily uptrend", "WARN")
        return

    # Chart-reading layer: candlestick patterns, S/R, divergence, multi-TF confluence
    chart_confluence = None
    if df_with_indicators is not None:
        try:
            chart = read_chart(ticker, df_with_indicators, current_price, trend["trend"])
            indicators.update(chart)
            chart_confluence = chart.get("confluence")
            # Direction-aware structural gates
            if side == "long" and chart_confluence == "strong_bear_confluence":
                log(AGENT, f"SKIP {ticker} long — strong bearish confluence (bull={chart['bull_signals']} bear={chart['bear_signals']})", "WARN")
                return
            if side == "short" and chart_confluence == "strong_bull_confluence":
                log(AGENT, f"SKIP {ticker} short — strong bullish confluence (bull={chart['bull_signals']} bear={chart['bear_signals']})", "WARN")
                return
            # Wall check — for longs check resistance above, for shorts check support below
            if side == "long":
                res_dist = chart.get("resistance_dist_pct")
                if res_dist is not None and 0 < res_dist < 0.4:
                    log(AGENT, f"SKIP {ticker} long — resistance only {res_dist:.2f}% away (no room)", "WARN")
                    return
            else:  # short
                sup_dist = chart.get("support_dist_pct")
                if sup_dist is not None and 0 < sup_dist < 0.4:
                    log(AGENT, f"SKIP {ticker} short — support only {sup_dist:.2f}% away (no room)", "WARN")
                    return
        except Exception as e:
            log(AGENT, f"Chart read failed {ticker}: {e}", "WARN")

    # ── Earnings calendar guard (binary event risk) ──────────────────────────
    # Skip entries within 24h of earnings — gaps on the announcement blow stops.
    try:
        mctx = build_market_context(ticker)
        indicators.update(mctx)
        days_to_earn = mctx.get("days_to_earnings")
        if days_to_earn is not None and 0 <= days_to_earn <= 1:
            log(AGENT, f"SKIP {ticker} {side} — earnings in {days_to_earn}d (binary event, too risky)", "WARN")
            return
    except Exception as e:
        log(AGENT, f"market_context fetch failed {ticker}: {e}", "WARN")

    # ── Anti-burn: AI verdict cache ──────────────────────────────────────────
    # Same ticker+strategy+side setup probably hasn't changed enough in 5 minutes
    # to warrant a fresh AI call. Cache verdicts unless price drifted > 0.5%.
    import time as _time
    cache_key = (ticker, strategy, side)
    cached = _AI_CACHE.get(cache_key)
    if cached:
        age = _time.time() - cached["t"]
        price_drift = abs(current_price - cached["price"]) / cached["price"] * 100
        if age < AI_CACHE_TTL_SEC and price_drift < AI_CACHE_PRICE_DRIFT_PCT:
            signal = cached["signal"]
        else:
            signal = None
    else:
        signal = None

    if signal is None:
        signal = evaluate_trade_entry(ticker, strategy, indicators, bias, acct_val)
        _AI_CACHE[cache_key] = {"t": _time.time(), "price": current_price, "signal": signal}
    if not signal.get("enter"):
        # Near-miss: AI was close to firing but bailed — notify so Joseph can override.
        # Window updated to track 0.55-MIN_CONFIDENCE (which is 0.62 right now).
        conf = signal.get("confidence", 0)
        if 0.55 <= conf < config.MIN_CONFIDENCE:
            try:
                _alerts.observation(
                    f"Near-miss {strategy.upper()} on {ticker}: confidence {conf:.2f} "
                    f"(just below {config.MIN_CONFIDENCE:.2f}). Reason: {signal.get('reason', '')[:120]}"
                )
            except Exception:
                pass
        return

    confidence = signal.get("confidence", 0)
    stop_pct = signal.get("stop_pct", 1.5)
    target_pct = signal.get("target_pct", 3.0)
    reasoning = signal.get("reason", "")

    size_multiplier = learning.kelly_fraction(strategy) if config.USE_KELLY_SIZING else 1.0

    # Place a BRACKET order — long uses market_buy (stop below, target above),
    # short uses market_short (inverted: stop above, target below). Either way
    # bracket children live on Alpaca's side and survive a process crash.
    if side == "short":
        result = market_short(AGENT, ticker, current_price,
                              size_multiplier=size_multiplier,
                              stop_pct=stop_pct, target_pct=target_pct)
    else:
        result = market_buy(AGENT, ticker, current_price,
                            size_multiplier=size_multiplier,
                            stop_pct=stop_pct, target_pct=target_pct)
    if not result:
        return

    context = _market_context()
    context.update(indicators)
    context["stop_pct"] = stop_pct
    context["target_pct"] = target_pct
    if extra_context:
        context.update(extra_context)

    trade_id = learning.record_entry(
        agent=AGENT, ticker=ticker, strategy=strategy,
        entry_price=current_price, qty=result["qty"],
        confidence=confidence, reasoning=reasoning, context=context,
    )

    TRACKED_POSITIONS[ticker] = {
        "trade_id": trade_id,
        "entry": current_price,
        "qty": result["qty"],
        "stop_pct": stop_pct,
        "target_pct": target_pct,
        "strategy": strategy,
        "confidence": confidence,
        "side": side,
    }
    log(AGENT, f"{strategy.upper()} {side.upper()} entry {ticker} @ ${current_price:.2f} | conf={confidence:.2f} | size={size_multiplier:.2f}x | bracket stop={stop_pct}% target={target_pct}%")


def _run_orb(ticker: str, bias: str, acct_val: float):
    """Opening range breakout — fires on EITHER side. Upside break = long entry,
    downside break = short entry. Both require volume confirmation."""
    orb = get_opening_range(ticker)
    if not orb:
        return
    df = get_price(ticker, period="1d", interval="1m")
    if df.empty:
        return
    current_price = float(df["Close"].iloc[-1])
    breakout_above = current_price > orb["high"]
    breakout_below = current_price < orb["low"]
    if not (breakout_above or breakout_below):
        return  # inside the range, no signal

    if not _volume_surge(df):
        direction = "upside" if breakout_above else "downside"
        log(AGENT, f"SKIP {ticker} ORB {direction} breakout — volume not confirming (below avg, dying volume)", "WARN")
        return

    df = get_indicators(df)
    last = df.iloc[-1]
    indicators = {
        "rsi": round(float(last.get("rsi", 50)), 2) if "rsi" in last.index else None,
        "current_price": current_price,
        "orb_high": orb["high"],
        "orb_low": orb["low"],
        "breakout_above": breakout_above,
        "breakout_below": breakout_below,
        "volume_surge": True,
    }
    side = "long" if breakout_above else "short"
    _enter_trade(ticker, "orb", current_price, indicators, bias, acct_val,
                  df_with_indicators=df, side=side)


def _run_vwap_rejection(ticker: str, bias: str, acct_val: float):
    """Mirror of VWAP bounce — when price spikes 0.2-1.2% ABOVE VWAP and starts
    curling back DOWN, take a short aiming for VWAP reclaim from above."""
    df = get_price(ticker, period="1d", interval="5m")
    if df.empty or len(df) < 10:
        return
    df = get_indicators(df)
    if "vwap" not in df.columns:
        return

    last = df.iloc[-1]
    prev = df.iloc[-2]
    current_price = float(last["Close"])
    vwap = float(last["vwap"])
    if vwap <= 0:
        return
    dist_pct = (current_price - vwap) / vwap * 100

    # Setup: price 0.2-1.2% ABOVE VWAP AND last bar is red (curl back down)
    if not (0.2 <= dist_pct <= 1.2):
        return
    if float(last["Close"]) >= float(last["Open"]):
        return  # not curling down yet
    if float(last["Close"]) >= float(prev["Close"]):
        return  # need confirmation of downward momentum

    if not _volume_surge(df):
        log(AGENT, f"SKIP {ticker} VWAP rejection — volume not confirming", "WARN")
        return

    indicators = {
        "current_price": current_price,
        "vwap": round(vwap, 2),
        "dist_from_vwap_pct": round(dist_pct, 2),
        "rsi": round(float(last.get("rsi", 50)), 2) if "rsi" in last.index else None,
        "setup": "vwap_rejection",
    }
    _enter_trade(ticker, "vwap_rejection", current_price, indicators, bias, acct_val,
                  extra_context={"vwap": vwap}, df_with_indicators=df, side="short")


def _run_gap_fill(ticker: str, gap_pct: float, bias: str, acct_val: float):
    import math
    # Tolerate None/NaN from get_gap_pct
    if gap_pct is None:
        return
    try:
        gap_f = float(gap_pct)
    except (TypeError, ValueError):
        return
    if math.isnan(gap_f) or abs(gap_f) < 2.0:
        return
    df = get_price(ticker, period="1d", interval="5m")
    if df.empty:
        return
    df = get_indicators(df)
    last = df.iloc[-1]
    # Robust Close extraction — handles None, np.nan, np.float64 NaN
    close_raw = last.get("Close")
    try:
        current_price = float(close_raw)
        if math.isnan(current_price):
            return
    except (TypeError, ValueError):
        return
    # Robust RSI — column may exist but hold None/NaN on fresh tickers
    rsi_val = None
    if "rsi" in last.index:
        rsi_raw = last.get("rsi")
        try:
            rsi_f = float(rsi_raw)
            if not math.isnan(rsi_f):
                rsi_val = round(rsi_f, 2)
        except (TypeError, ValueError):
            rsi_val = None
    indicators = {
        "current_price": current_price,
        "gap_pct": gap_f,
        "rsi": rsi_val,
    }
    _enter_trade(ticker, "gap_fill", current_price, indicators, bias, acct_val,
                  extra_context={"gap_pct": gap_f}, df_with_indicators=df)


def _run_vwap_bounce(ticker: str, bias: str, acct_val: float):
    """Intraday VWAP bounce: when price dips 0.4-0.8% below VWAP and starts curling
    back up, take a long aiming for VWAP reclaim. Fires multiple times per day per
    ticker on a normal session — this is the workhorse to keep the bot busy."""
    df = get_price(ticker, period="1d", interval="5m")
    if df.empty or len(df) < 10:
        return
    df = get_indicators(df)
    if "vwap" not in df.columns:
        return

    last = df.iloc[-1]
    prev = df.iloc[-2]
    current_price = float(last["Close"])
    vwap = float(last["vwap"])
    if vwap <= 0:
        return
    dist_pct = (current_price - vwap) / vwap * 100

    # Setup: price 0.2–1.2% below VWAP AND last bar is green (curl back up).
    # Widened from (-0.8, -0.4) — that window was so narrow it almost never hit.
    if not (-1.2 <= dist_pct <= -0.2):
        return
    if float(last["Close"]) <= float(last["Open"]):
        return  # not curling up yet
    if float(last["Close"]) <= float(prev["Close"]):
        return  # need confirmation of upward momentum

    # Volume confirms the bounce
    if not _volume_surge(df):
        log(AGENT, f"SKIP {ticker} VWAP bounce — volume not confirming", "WARN")
        return

    indicators = {
        "current_price": current_price,
        "vwap": round(vwap, 2),
        "dist_from_vwap_pct": round(dist_pct, 2),
        "rsi": round(float(last.get("rsi", 50)), 2) if "rsi" in last.index else None,
        "setup": "vwap_bounce",
    }
    _enter_trade(ticker, "vwap_bounce", current_price, indicators, bias, acct_val,
                  extra_context={"vwap": vwap}, df_with_indicators=df)


def _run_rsi_mean_reversion(ticker: str, bias: str, acct_val: float):
    """Intraday RSI mean reversion: long when 5m RSI dips below 30 AND starts curling
    up. Best in choppy / range-bound conditions which dominate most mid-day periods."""
    df = get_price(ticker, period="1d", interval="5m")
    if df.empty or len(df) < 20:
        return
    df = get_indicators(df)
    if "rsi" not in df.columns:
        return

    last = df.iloc[-1]
    prev = df.iloc[-2]
    rsi_now = float(last.get("rsi", 50))
    rsi_prev = float(prev.get("rsi", 50))
    current_price = float(last["Close"])

    # Setup: previous bar was oversold and current bar is curling up
    if not (rsi_prev < 30 and rsi_now > rsi_prev):
        return
    if float(last["Close"]) <= float(last["Open"]):
        return  # last bar must be green (the curl)

    indicators = {
        "current_price": current_price,
        "rsi": round(rsi_now, 2),
        "rsi_prev": round(rsi_prev, 2),
        "setup": "rsi_oversold_curl",
    }
    _enter_trade(ticker, "rsi_mean_reversion", current_price, indicators, bias,
                  acct_val, df_with_indicators=df)


def _reconcile_exits():
    """Trades on Alpaca close via the bracket order's stop or target.
    We detect this by checking which TRACKED_POSITIONS no longer have a broker position,
    then record the outcome using the actual fill price from the closed trade.
    We ALSO log_trade the SELL with pnl so the daily-loss halt sees it."""
    if not TRACKED_POSITIONS:
        return
    broker_positions = {p["ticker"]: p for p in get_open_positions()}
    for ticker, pos in list(TRACKED_POSITIONS.items()):
        if ticker in broker_positions:
            continue
        # Position closed by bracket order — get the most recent fill price
        try:
            df = get_price(ticker, period="1d", interval="1m")
            exit_price = float(df["Close"].iloc[-1]) if not df.empty else pos["entry"]
        except Exception:
            exit_price = pos["entry"]
        pnl = (exit_price - pos["entry"]) * pos["qty"]
        # CRITICAL: log the trade with pnl so daily-loss halt accounting works
        log_trade(AGENT, ticker, "SELL", pos["qty"], exit_price, pnl)
        log(AGENT, f"BRACKET CLOSED {ticker} @ ~${exit_price:.2f} | pnl=${pnl:+.2f}")
        outcome = learning.record_exit(pos["trade_id"], exit_price, "bracket", pos["stop_pct"])
        if outcome:
            log(AGENT, f"Trade #{pos['trade_id']} outcome: {outcome['outcome']} | R={outcome['r_multiple']:.2f}")
        del TRACKED_POSITIONS[ticker]


def _force_close_all(reason: str):
    """Close every stock position the market agent is tracking.
    Use per-ticker close_position so we don't touch BTC (managed by bitcoin_agent).
    close_position cancels the bracket children first so the market sell isn't
    rejected for insufficient qty."""
    if not TRACKED_POSITIONS:
        return
    log(AGENT, f"Force-close all stock positions ({reason})")
    for ticker, pos in list(TRACKED_POSITIONS.items()):
        try:
            df = get_price(ticker, period="1d", interval="1m")
            current_price = float(df["Close"].iloc[-1]) if not df.empty else pos["entry"]
        except Exception:
            current_price = pos["entry"]
        pnl = (current_price - pos["entry"]) * pos["qty"]
        if close_position(AGENT, ticker):
            log_trade(AGENT, ticker, "SELL", pos["qty"], current_price, pnl)
            log(AGENT, f"FORCE CLOSED {ticker} @ ~${current_price:.2f} | pnl=${pnl:+.2f}")
            learning.record_exit(pos["trade_id"], current_price, reason, pos["stop_pct"])
        else:
            log(AGENT, f"FORCE CLOSE FAILED {ticker} — will retry next cycle", "ERROR")
            continue
        del TRACKED_POSITIONS[ticker]


def run_loop():
    init_db()
    _hydrate_from_db()
    log(AGENT, f"Market agent started — {len(TRACKED_POSITIONS)} trades rehydrated, waiting for market open")

    while True:
        try:
            if is_halted():
                if TRACKED_POSITIONS:
                    _force_close_all("system_halt")
                time.sleep(300)
                continue

            if not _market_is_open():
                time.sleep(60)
                continue

            if _near_close():
                if TRACKED_POSITIONS:
                    _force_close_all("near_close")
                time.sleep(300)
                continue

            today = datetime.now(ET).date().isoformat()
            plan = get_daily_plan(today)
            if not plan:
                log(AGENT, "No daily plan — waiting for pre-market agent", "WARN")
                time.sleep(120)
                continue

            bias = plan.get("bias", "neutral")
            tickers = plan.get("tickers", [])
            client = get_client()
            acct_val = account_value(client)
            open_count = len(get_open_positions())

            # Run every non-paused strategy per ticker, filtered by current
            # market regime. Mean reversion in a strong trend bleeds; ORB in
            # a tight range whipsaws. detect_regime() returns once per 5 min.
            from core.market_data import get_gap_pct
            from core.regime import detect_regime, should_run_strategy
            try:
                vix_val = None
                try:
                    from core.market_data import get_vix
                    vix_val = (get_vix() or {}).get("vix")
                except Exception:
                    pass
                regime_info = detect_regime("SPY", vix_level=vix_val)
                regime = regime_info.get("regime", "unknown")
            except Exception as e:
                regime = "unknown"
                log(AGENT, f"regime detect failed: {e}", "WARN")

            active_strategies = []
            suppressed = []
            for s in ["orb", "gap_fill", "vwap_bounce", "vwap_rejection", "rsi_mean_reversion"]:
                if learning.is_strategy_paused(s):
                    continue
                if not should_run_strategy(s, regime):
                    suppressed.append(s)
                    continue
                active_strategies.append(s)
            if regime != "unknown":
                log(AGENT, f"Regime: {regime} | active: {active_strategies} | suppressed: {suppressed}")

            for ticker in tickers:
                if open_count >= config.MAX_OPEN_POSITIONS:
                    break
                for s in active_strategies:
                    if ticker in TRACKED_POSITIONS:
                        break  # already in position on this ticker
                    try:
                        if s == "orb":
                            _run_orb(ticker, bias, acct_val)
                        elif s == "gap_fill":
                            _run_gap_fill(ticker, get_gap_pct(ticker), bias, acct_val)
                        elif s == "vwap_bounce":
                            _run_vwap_bounce(ticker, bias, acct_val)
                        elif s == "vwap_rejection":
                            _run_vwap_rejection(ticker, bias, acct_val)
                        elif s == "rsi_mean_reversion":
                            _run_rsi_mean_reversion(ticker, bias, acct_val)
                    except Exception as e:
                        log(AGENT, f"Strategy {s} error {ticker}: {e}", "ERROR")
                # Refresh open count after each ticker in case we just entered one
                open_count = len(get_open_positions())

            _reconcile_exits()
        except Exception as e:
            log(AGENT, f"Loop error: {e}", "ERROR")

        # Loop cadence — 90s instead of 60s. Combined with the per-ticker AI
        # cache (5-min TTL), this cuts AI calls by roughly 60% without losing
        # meaningful signal coverage. Real intraday setups last longer than 90s.
        time.sleep(90)


if __name__ == "__main__":
    run_loop()
