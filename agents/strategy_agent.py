"""
Nightly backtester. Uses INTRADAY bars for intraday strategies (ORB, gap-fill,
VWAP-bounce) and DAILY bars for swing strategies (RSI mean-reversion, momentum).
Win rates from these backtests are blended with live paper-trade results so the
bot trades what actually works for IT, not just what worked historically.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pandas as pd
import numpy as np
import yfinance as yf
from core.state import log, get_watchlist, set_strategy_scores, init_db
from core.market_data import get_daily, _flat
from core import learning

AGENT = "strategy"

STRATEGIES = ["orb", "gap_fill", "rsi_mean_reversion", "vwap_bounce", "momentum"]


def _intraday(ticker: str) -> pd.DataFrame:
    """yfinance only allows ~60 days of 5m bars — that's the best we get for free."""
    df = _flat(yf.download(ticker, period="60d", interval="5m", progress=False, auto_adjust=True))
    df.dropna(inplace=True)
    return df


def _backtest_orb(df_intra: pd.DataFrame) -> dict:
    """Real ORB: per-day, the first 5-min bar sets the range. Long if a later bar breaks above.
    Exits at 2x stop (target_pct = 2 * stop_pct) or stop hit, whichever comes first."""
    if df_intra.empty:
        return {"strategy": "orb", "win_rate": 0, "avg_r": 0, "max_dd": 0}
    df_intra = df_intra.copy()
    df_intra["date"] = df_intra.index.date
    wins, losses, rs = [], [], []
    for date, day_df in df_intra.groupby("date"):
        if len(day_df) < 10:
            continue
        opener = day_df.iloc[0]
        orb_high = float(opener["High"])
        # Walk forward through the day looking for breakout
        for i in range(1, len(day_df)):
            bar = day_df.iloc[i]
            if float(bar["High"]) > orb_high:
                entry = orb_high
                stop = entry * 0.985
                target = entry * 1.03  # 2:1 R/R
                # Walk remainder of day to see if target or stop hits first
                rest = day_df.iloc[i:]
                hit_target_idx = rest.index[rest["High"] >= target].min() if (rest["High"] >= target).any() else None
                hit_stop_idx = rest.index[rest["Low"] <= stop].min() if (rest["Low"] <= stop).any() else None
                if hit_target_idx and (not hit_stop_idx or hit_target_idx <= hit_stop_idx):
                    wins.append(2); rs.append(2)
                elif hit_stop_idx:
                    losses.append(-1); rs.append(-1)
                break
    total = len(wins) + len(losses)
    return {
        "strategy": "orb",
        "win_rate": len(wins) / total if total else 0,
        "avg_r": float(np.mean(rs)) if rs else 0,
        "max_dd": float(min(rs)) if rs else 0,
    }


def _backtest_gap_fill(df_intra: pd.DataFrame) -> dict:
    """Real gap-fill: per-day, if open gaps >= 2% above prev close, short the gap with
    prev close as target. Use intraday data so we see when target or stop hits."""
    if df_intra.empty:
        return {"strategy": "gap_fill", "win_rate": 0, "avg_r": 0, "max_dd": 0}
    df = df_intra.copy()
    df["date"] = df.index.date
    days = list(df.groupby("date"))
    wins, losses, rs = [], [], []
    for i in range(1, len(days)):
        _, prev_day = days[i - 1]
        _, today_df = days[i]
        if prev_day.empty or today_df.empty:
            continue
        prev_close = float(prev_day["Close"].iloc[-1])
        today_open = float(today_df["Open"].iloc[0])
        gap_pct = (today_open - prev_close) / prev_close * 100
        if abs(gap_pct) < 2:
            continue
        if gap_pct > 0:
            entry = today_open
            target = prev_close
            stop = entry * 1.02
            hit_target_idx = today_df.index[today_df["Low"] <= target].min() if (today_df["Low"] <= target).any() else None
            hit_stop_idx = today_df.index[today_df["High"] >= stop].min() if (today_df["High"] >= stop).any() else None
            r = (entry - target) / (stop - entry) if stop != entry else 0
            if hit_target_idx and (not hit_stop_idx or hit_target_idx <= hit_stop_idx):
                wins.append(r); rs.append(r)
            elif hit_stop_idx:
                losses.append(-1); rs.append(-1)
    total = len(wins) + len(losses)
    return {
        "strategy": "gap_fill",
        "win_rate": len(wins) / total if total else 0,
        "avg_r": float(np.mean(rs)) if rs else 0,
        "max_dd": float(min(rs)) if rs else 0,
    }


def _backtest_vwap(df_intra: pd.DataFrame) -> dict:
    """Real VWAP bounce: per-day, when price dips 0.5% below intraday VWAP and recovers."""
    if df_intra.empty:
        return {"strategy": "vwap_bounce", "win_rate": 0, "avg_r": 0, "max_dd": 0}
    df = df_intra.copy()
    df["date"] = df.index.date
    wins, losses, rs = [], [], []
    for date, day in df.groupby("date"):
        if len(day) < 20:
            continue
        typical = (day["High"] + day["Low"] + day["Close"]) / 3
        vwap_series = (typical * day["Volume"]).cumsum() / day["Volume"].cumsum()
        for i in range(5, len(day) - 1):
            entry = float(day["Close"].iloc[i])
            vwap_val = float(vwap_series.iloc[i])
            if entry < vwap_val * 0.995:
                target = vwap_val
                stop = entry * 0.985
                rest = day.iloc[i+1:]
                if rest.empty: continue
                hit_target_idx = rest.index[rest["High"] >= target].min() if (rest["High"] >= target).any() else None
                hit_stop_idx = rest.index[rest["Low"] <= stop].min() if (rest["Low"] <= stop).any() else None
                r = (target - entry) / (entry - stop) if entry != stop else 0
                if hit_target_idx and (not hit_stop_idx or hit_target_idx <= hit_stop_idx):
                    wins.append(r); rs.append(r)
                elif hit_stop_idx:
                    losses.append(-1); rs.append(-1)
                break  # one trade per day per setup
    total = len(wins) + len(losses)
    return {
        "strategy": "vwap_bounce",
        "win_rate": len(wins) / total if total else 0,
        "avg_r": float(np.mean(rs)) if rs else 0,
        "max_dd": float(min(rs)) if rs else 0,
    }


def _backtest_rsi(df_daily: pd.DataFrame) -> dict:
    """RSI mean reversion is a swing strategy — daily bars are correct here."""
    import pandas_ta as ta
    close = df_daily["Close"].squeeze()
    rsi = ta.rsi(close, length=14)
    wins, losses, rs = [], [], []
    for i in range(15, len(df_daily) - 2):
        if rsi is None or i >= len(rsi): continue
        r_val = float(rsi.iloc[i])
        entry = float(df_daily.iloc[i]["Close"])
        if r_val < 30:
            target = entry * 1.02
            stop = entry * 0.985
            r = (target - entry) / (entry - stop) if entry != stop else 0
            next2 = df_daily.iloc[i+1:i+3]
            hit_target = (next2["High"] >= target).any()
            hit_stop = (next2["Low"] <= stop).any()
            if hit_target and not hit_stop:
                wins.append(r); rs.append(r)
            elif hit_stop:
                losses.append(-1); rs.append(-1)
    total = len(wins) + len(losses)
    return {
        "strategy": "rsi_mean_reversion",
        "win_rate": len(wins) / total if total else 0,
        "avg_r": float(np.mean(rs)) if rs else 0,
        "max_dd": float(min(rs)) if rs else 0,
    }


def _backtest_momentum(df_daily: pd.DataFrame) -> dict:
    """Momentum is a swing strategy — daily bars are correct."""
    wins, losses, rs = [], [], []
    for i in range(20, len(df_daily) - 3):
        past = df_daily.iloc[i - 20:i]["Close"]
        momentum = (float(past.iloc[-1]) - float(past.iloc[0])) / float(past.iloc[0])
        entry = float(df_daily.iloc[i]["Close"])
        if momentum > 0.05:
            target = entry * 1.02
            stop = entry * 0.985
            r = (target - entry) / (entry - stop) if entry != stop else 0
            next3 = df_daily.iloc[i+1:i+4]
            hit_target = (next3["High"] >= target).any()
            hit_stop = (next3["Low"] <= stop).any()
            if hit_target and not hit_stop:
                wins.append(r); rs.append(r)
            elif hit_stop:
                losses.append(-1); rs.append(-1)
    total = len(wins) + len(losses)
    return {
        "strategy": "momentum",
        "win_rate": len(wins) / total if total else 0,
        "avg_r": float(np.mean(rs)) if rs else 0,
        "max_dd": float(min(rs)) if rs else 0,
    }


INTRADAY_FNS = {
    "orb": _backtest_orb,
    "gap_fill": _backtest_gap_fill,
    "vwap_bounce": _backtest_vwap,
}
DAILY_FNS = {
    "rsi_mean_reversion": _backtest_rsi,
    "momentum": _backtest_momentum,
}


def run():
    init_db()
    log(AGENT, "Strategy research agent starting — intraday for ORB/gap/VWAP, daily for RSI/momentum")
    watchlist = get_watchlist()[:15] or ["SPY", "QQQ", "AAPL", "TSLA", "NVDA", "META", "AMZN", "MSFT"]

    aggregated: dict[str, list] = {s: [] for s in STRATEGIES}

    for ticker in watchlist:
        try:
            df_intra = _intraday(ticker)
            for strategy, fn in INTRADAY_FNS.items():
                aggregated[strategy].append(fn(df_intra))
        except Exception as e:
            log(AGENT, f"Intraday backtest failed {ticker}: {e}", "WARN")
        try:
            df_daily = get_daily(ticker, period="1y")
            if len(df_daily) >= 30:
                for strategy, fn in DAILY_FNS.items():
                    aggregated[strategy].append(fn(df_daily))
            log(AGENT, f"Backtested {ticker}")
        except Exception as e:
            log(AGENT, f"Daily backtest failed {ticker}: {e}", "WARN")

    scores = []
    for strategy, results in aggregated.items():
        if not results:
            continue
        backtest_wr = float(np.mean([r["win_rate"] for r in results]))
        blended_wr = learning.blended_strategy_score(strategy, backtest_wr)
        scores.append({
            "strategy": strategy,
            "win_rate": blended_wr,
            "avg_r": float(np.mean([r["avg_r"] for r in results])),
            "max_dd": float(np.min([r["max_dd"] for r in results])),
        })
        if blended_wr != backtest_wr:
            log(AGENT, f"{strategy}: backtest={backtest_wr:.2f} → blended={blended_wr:.2f} (live paper results applied)")

    scores.sort(key=lambda x: x["win_rate"], reverse=True)
    set_strategy_scores(scores)
    if scores:
        log(AGENT, f"Strategy scores saved | top: {scores[0]['strategy']} win_rate={scores[0]['win_rate']:.2f}")
    else:
        log(AGENT, "No strategy scores generated", "WARN")


if __name__ == "__main__":
    run()
