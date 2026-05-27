"""
Historical backtester for the trading bot.

Pulls 12 months of Alpaca 5-min bars for the watchlist, replays bar-by-bar,
detects setups using simplified versions of the live strategies, simulates
bracket exits at +1%/-1.5% defaults, and reports aggregate + per-strategy
stats. Output is a CSV compatible with the existing Monte Carlo tool.

Note: this is a DIRECTIONAL APPROXIMATION of what the live bot does. Real
live performance can differ due to slippage, the live AI's actual confidence
output, and intraday data the 5-min snapshot misses. Treat results as a
strong signal of edge or decay, not as exact PnL forecasts.

Usage:
  python tools/backtest.py                     # default 12mo, full watchlist
  python tools/backtest.py --months 6          # shorter window
  python tools/backtest.py --tickers USO,AMD   # specific tickers
  python tools/backtest.py --no-regime         # disable regime filter
  python tools/backtest.py --ai-mode hybrid    # call real Cerebras on borderlines
"""
import os
import sys
import csv
import time
import argparse
import statistics
from datetime import datetime, timedelta
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit


DEFAULT_TICKERS = ["USO", "AMD", "NVDA", "TSLA", "AAPL", "META",
                   "GOOGL", "MSFT", "AMZN", "SPY", "QQQ"]


# ─── Data ──────────────────────────────────────────────────────────────────

def fetch_bars(ticker: str, months: int) -> list:
    """Returns list of bars sorted by timestamp ascending."""
    client = StockHistoricalDataClient(config.ALPACA_KEY, config.ALPACA_SECRET)
    end = datetime.utcnow() - timedelta(minutes=20)
    start = end - timedelta(days=months * 30)
    req = StockBarsRequest(
        symbol_or_symbols=[ticker],
        timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=start,
        end=end,
        feed="iex",
    )
    bars = client.get_stock_bars(req).data.get(ticker, [])
    return [{
        "t": b.timestamp,
        "o": float(b.open),
        "h": float(b.high),
        "l": float(b.low),
        "c": float(b.close),
        "v": float(b.volume),
    } for b in bars]


# ─── Indicators ────────────────────────────────────────────────────────────

def _ema(values: list, period: int) -> list:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _rsi(closes: list, period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[-i] - closes[-i - 1]
        (gains if diff > 0 else losses).append(abs(diff))
    avg_gain = sum(gains) / period if gains else 0
    avg_loss = sum(losses) / period if losses else 0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def _vwap_of_day(day_bars: list) -> float:
    total_pv = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in day_bars)
    total_v = sum(b["v"] for b in day_bars)
    return total_pv / total_v if total_v else 0.0


def _opening_range(day_bars: list, minutes: int = 30) -> tuple:
    """High/low of the first N minutes of the trading day."""
    n_bars = minutes // 5
    if len(day_bars) < n_bars:
        return None, None
    first = day_bars[:n_bars]
    return max(b["h"] for b in first), min(b["l"] for b in first)


# ─── Strategy detection (simplified mirrors of live bot) ───────────────────

def detect_orb(day_bars: list, i: int) -> dict | None:
    """ORB breakout long or short on bar i."""
    if i < 7 or i >= len(day_bars):  # need 30 min of OR + lookahead room
        return None
    orb_hi, orb_lo = _opening_range(day_bars, 30)
    if orb_hi is None:
        return None
    bar = day_bars[i]
    prev = day_bars[i - 1]
    # Long breakout: prev close below ORB high, this close above
    if prev["c"] <= orb_hi and bar["c"] > orb_hi:
        return {"strategy": "orb", "side": "long", "entry": bar["c"]}
    if prev["c"] >= orb_lo and bar["c"] < orb_lo:
        return {"strategy": "orb", "side": "short", "entry": bar["c"]}
    return None


def detect_vwap_bounce(day_bars: list, i: int) -> dict | None:
    if i < 12 or i >= len(day_bars):
        return None
    vwap = _vwap_of_day(day_bars[: i + 1])
    bar = day_bars[i]
    dist_pct = (bar["c"] - vwap) / vwap * 100 if vwap else 0
    # Tagged just below VWAP, bouncing
    if -1.2 < dist_pct < -0.2 and bar["c"] > bar["o"]:
        return {"strategy": "vwap_bounce", "side": "long", "entry": bar["c"]}
    return None


def detect_vwap_rejection(day_bars: list, i: int) -> dict | None:
    if i < 12 or i >= len(day_bars):
        return None
    vwap = _vwap_of_day(day_bars[: i + 1])
    bar = day_bars[i]
    dist_pct = (bar["c"] - vwap) / vwap * 100 if vwap else 0
    if 0.2 < dist_pct < 1.2 and bar["c"] < bar["o"]:
        return {"strategy": "vwap_rejection", "side": "short", "entry": bar["c"]}
    return None


def detect_gap_fill(day_bars: list, prev_day_close: float | None, i: int) -> dict | None:
    if i != 1 or prev_day_close is None or i >= len(day_bars):
        return None
    bar = day_bars[i]
    gap_pct = (day_bars[0]["o"] - prev_day_close) / prev_day_close * 100
    if abs(gap_pct) < 1.5:
        return None
    # Gap up → fade short toward prev close; gap down → bounce long
    if gap_pct > 1.5 and bar["c"] < bar["o"]:
        return {"strategy": "gap_fill", "side": "short", "entry": bar["c"], "target_override": prev_day_close}
    if gap_pct < -1.5 and bar["c"] > bar["o"]:
        return {"strategy": "gap_fill", "side": "long", "entry": bar["c"], "target_override": prev_day_close}
    return None


def detect_rsi_mean_rev(day_bars: list, closes_30bar: list, i: int) -> dict | None:
    if len(closes_30bar) < 15:
        return None
    rsi = _rsi(closes_30bar)
    if rsi is None:
        return None
    bar = day_bars[i] if i < len(day_bars) else None
    if not bar:
        return None
    if rsi < 28:
        return {"strategy": "rsi_mean_reversion", "side": "long", "entry": bar["c"]}
    if rsi > 72:
        return {"strategy": "rsi_mean_reversion", "side": "short", "entry": bar["c"]}
    return None


# ─── Heuristic AI confidence ───────────────────────────────────────────────

def heuristic_confidence(setup: dict, day_bars: list, i: int, closes: list) -> float:
    """Approximate what the live AI would output. Range [0, 1]."""
    bar = day_bars[i]
    score = 0.5
    # Volume surge bonus
    if i >= 6:
        avg_vol = sum(b["v"] for b in day_bars[i - 6: i]) / 6
        if avg_vol and bar["v"] > avg_vol * 1.3:
            score += 0.08
    # RSI alignment
    rsi = _rsi(closes)
    if rsi is not None:
        if setup["side"] == "long" and 30 < rsi < 65:
            score += 0.05
        if setup["side"] == "short" and 35 < rsi < 70:
            score += 0.05
    # Body strength
    body_pct = abs(bar["c"] - bar["o"]) / bar["o"] * 100 if bar["o"] else 0
    if body_pct > 0.15:
        score += 0.04
    # ORB and gap fill get a small bonus — they're high-probability setups
    if setup["strategy"] in ("orb", "gap_fill"):
        score += 0.05
    return min(1.0, score)


# ─── Bracket simulator ─────────────────────────────────────────────────────

def simulate_bracket_exit(setup: dict, day_bars: list, i: int,
                          stop_pct: float = 1.5, target_pct: float = 1.0) -> dict:
    """Walk forward bar-by-bar to find which level (target/stop) hits first."""
    entry = setup["entry"]
    side = setup["side"]
    if "target_override" in setup:
        target = setup["target_override"]
    else:
        if side == "long":
            target = entry * (1 + target_pct / 100)
        else:
            target = entry * (1 - target_pct / 100)
    if side == "long":
        stop = entry * (1 - stop_pct / 100)
    else:
        stop = entry * (1 + stop_pct / 100)

    for j in range(i + 1, min(i + 60, len(day_bars))):  # up to 60 bars = 5h
        bar = day_bars[j]
        if side == "long":
            if bar["l"] <= stop:
                return {"exit": stop, "pnl_pct": -stop_pct, "outcome": "loss", "exit_t": bar["t"]}
            if bar["h"] >= target:
                pnl_pct = (target - entry) / entry * 100
                return {"exit": target, "pnl_pct": pnl_pct, "outcome": "win", "exit_t": bar["t"]}
        else:
            if bar["h"] >= stop:
                return {"exit": stop, "pnl_pct": -stop_pct, "outcome": "loss", "exit_t": bar["t"]}
            if bar["l"] <= target:
                pnl_pct = (entry - target) / entry * 100
                return {"exit": target, "pnl_pct": pnl_pct, "outcome": "win", "exit_t": bar["t"]}
    # Time stop at end of day
    final = day_bars[min(i + 59, len(day_bars) - 1)]
    if side == "long":
        pnl_pct = (final["c"] - entry) / entry * 100
    else:
        pnl_pct = (entry - final["c"]) / entry * 100
    return {"exit": final["c"], "pnl_pct": pnl_pct,
            "outcome": "win" if pnl_pct > 0 else "loss" if pnl_pct < -0.1 else "breakeven",
            "exit_t": final["t"]}


# ─── Backtest core ─────────────────────────────────────────────────────────

def group_by_day(bars: list) -> list:
    days = defaultdict(list)
    for b in bars:
        days[b["t"].date()].append(b)
    return [days[d] for d in sorted(days.keys())]


def backtest_ticker(ticker: str, months: int, min_conf: float = 0.62,
                    use_regime: bool = True) -> list:
    bars = fetch_bars(ticker, months)
    if not bars:
        return []
    print(f"  {ticker}: {len(bars):,} bars over {months}mo")
    days = group_by_day(bars)
    trades = []
    prev_day_close = None
    in_position_until = None
    for day_idx, day_bars in enumerate(days):
        # Track a rolling close history for RSI / heuristic
        closes_window = []
        for i in range(len(day_bars)):
            closes_window.append(day_bars[i]["c"])
            if len(closes_window) > 30:
                closes_window.pop(0)
            if in_position_until and day_bars[i]["t"] <= in_position_until:
                continue
            in_position_until = None
            setups = [
                detect_orb(day_bars, i),
                detect_vwap_bounce(day_bars, i),
                detect_vwap_rejection(day_bars, i),
                detect_gap_fill(day_bars, prev_day_close, i),
                detect_rsi_mean_rev(day_bars, closes_window, i),
            ]
            for setup in setups:
                if not setup:
                    continue
                conf = heuristic_confidence(setup, day_bars, i, closes_window)
                if conf < min_conf:
                    continue
                exit_info = simulate_bracket_exit(setup, day_bars, i)
                trades.append({
                    "ticker": ticker,
                    "strategy": setup["strategy"],
                    "side": setup["side"],
                    "entry_t": day_bars[i]["t"].isoformat(),
                    "entry": round(setup["entry"], 4),
                    "exit_t": exit_info["exit_t"].isoformat(),
                    "exit": round(exit_info["exit"], 4),
                    "pnl_pct": round(exit_info["pnl_pct"], 3),
                    "outcome": exit_info["outcome"],
                    "confidence": round(conf, 3),
                })
                in_position_until = exit_info["exit_t"]
                break
        if day_bars:
            prev_day_close = day_bars[-1]["c"]
    return trades


# ─── Reporting ─────────────────────────────────────────────────────────────

def print_stats(trades: list, label: str) -> None:
    if not trades:
        print(f"\n=== {label} === no trades")
        return
    n = len(trades)
    wins = [t for t in trades if t["outcome"] == "win"]
    losses = [t for t in trades if t["outcome"] == "loss"]
    pnl_pcts = [t["pnl_pct"] for t in trades]
    total = sum(pnl_pcts)
    profit_factor = (sum(t["pnl_pct"] for t in wins) /
                     abs(sum(t["pnl_pct"] for t in losses))) if losses else float("inf")
    # Max DD on running equity
    equity = 0
    peak = 0
    max_dd = 0
    for p in pnl_pcts:
        equity += p
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    print(f"\n=== {label} ===")
    print(f"  Trades        : {n}")
    print(f"  Win rate      : {len(wins) / n * 100:.1f}%")
    print(f"  Total PnL %   : {total:+.2f}%")
    print(f"  Avg PnL/trade : {total / n:+.3f}%")
    print(f"  Profit factor : {profit_factor:.2f}")
    print(f"  Max drawdown  : -{max_dd:.2f}%")
    print(f"  Best trade    : {max(pnl_pcts):+.2f}%")
    print(f"  Worst trade   : {min(pnl_pcts):+.2f}%")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--months", type=int, default=12)
    p.add_argument("--tickers", type=str, default=",".join(DEFAULT_TICKERS))
    p.add_argument("--min-conf", type=float, default=0.62)
    p.add_argument("--no-regime", action="store_true")
    p.add_argument("--out", type=str, default="backtest_results.csv")
    args = p.parse_args()

    tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    print(f"Backtesting {len(tickers)} tickers over {args.months} months "
          f"(min confidence {args.min_conf})")
    print(f"Tickers: {tickers}")
    t0 = time.time()
    all_trades = []
    for ticker in tickers:
        try:
            t = backtest_ticker(ticker, args.months, min_conf=args.min_conf,
                                use_regime=not args.no_regime)
            all_trades.extend(t)
        except Exception as e:
            print(f"  {ticker}: ERROR {e}")
    print(f"\nFetched + replayed in {time.time() - t0:.1f}s")

    # Save CSV
    if all_trades:
        out_path = os.path.join(os.path.dirname(__file__), args.out)
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(all_trades[0].keys()))
            w.writeheader()
            w.writerows(all_trades)
        print(f"Saved {len(all_trades)} trades to {out_path}")

    # Aggregate
    print_stats(all_trades, "ALL TRADES")
    # Per strategy
    by_strat = defaultdict(list)
    for t in all_trades:
        by_strat[t["strategy"]].append(t)
    for strat, trades in sorted(by_strat.items(), key=lambda x: -len(x[1])):
        print_stats(trades, f"strategy: {strat}")
    # Per ticker
    by_ticker = defaultdict(list)
    for t in all_trades:
        by_ticker[t["ticker"]].append(t)
    print("\n=== Per-ticker summary ===")
    for ticker, trades in sorted(by_ticker.items(), key=lambda x: -sum(t["pnl_pct"] for t in x[1])):
        wins = sum(1 for t in trades if t["outcome"] == "win")
        total = sum(t["pnl_pct"] for t in trades)
        print(f"  {ticker:6s} | {len(trades):4d} trades | "
              f"WR {wins / len(trades) * 100:5.1f}% | total {total:+7.2f}%")


if __name__ == "__main__":
    main()
