"""
Chart-reading layer — gives the bot the kind of structural read a human gets
from looking at a chart: candlestick patterns, support/resistance zones,
RSI divergence, multi-timeframe trend confluence.

Pure pandas — no TA-Lib (Windows install is painful) and no scipy.
"""
import pandas as pd
import numpy as np
import yfinance as yf
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from core.market_data import _flat


# ---------- Candlestick patterns ----------

def _body(o: float, c: float) -> float:
    return abs(c - o)


def _upper_wick(o: float, h: float, c: float) -> float:
    return h - max(o, c)


def _lower_wick(o: float, l: float, c: float) -> float:
    return min(o, c) - l


def detect_candlestick_pattern(df: pd.DataFrame) -> dict:
    """Look at the last 3 candles and label any classic pattern present.
    Returns a dict with a pattern name and bias (bullish/bearish/neutral/none)."""
    if len(df) < 3:
        return {"pattern": "none", "bias": "neutral"}

    last = df.iloc[-1]
    prev = df.iloc[-2]
    prev2 = df.iloc[-3]

    o, h, l, c = float(last["Open"]), float(last["High"]), float(last["Low"]), float(last["Close"])
    po, ph, pl, pc = float(prev["Open"]), float(prev["High"]), float(prev["Low"]), float(prev["Close"])

    body = _body(o, c)
    prev_body = _body(po, pc)
    full_range = h - l
    if full_range == 0:
        return {"pattern": "none", "bias": "neutral"}

    upper = _upper_wick(o, h, c)
    lower = _lower_wick(o, l, c)

    # Doji: body < 10% of range
    if body / full_range < 0.10:
        return {"pattern": "doji", "bias": "neutral"}

    # Hammer: small body in upper third, lower wick >= 2x body. Bullish reversal.
    if lower >= 2 * body and upper < body and c > o:
        return {"pattern": "hammer", "bias": "bullish"}

    # Shooting star: small body in lower third, upper wick >= 2x body. Bearish reversal.
    if upper >= 2 * body and lower < body and c < o:
        return {"pattern": "shooting_star", "bias": "bearish"}

    # Bullish engulfing: prev red, current green that fully engulfs prev body
    if pc < po and c > o and o <= pc and c >= po and body > prev_body:
        return {"pattern": "bullish_engulfing", "bias": "bullish"}

    # Bearish engulfing: prev green, current red that fully engulfs prev body
    if pc > po and c < o and o >= pc and c <= po and body > prev_body:
        return {"pattern": "bearish_engulfing", "bias": "bearish"}

    # Three white soldiers: 3 consecutive green closes, each higher
    p2o, p2c = float(prev2["Open"]), float(prev2["Close"])
    if (c > o) and (pc > po) and (p2c > p2o) and c > pc > p2c:
        return {"pattern": "three_white_soldiers", "bias": "bullish"}

    # Three black crows: 3 consecutive red closes, each lower
    if (c < o) and (pc < po) and (p2c < p2o) and c < pc < p2c:
        return {"pattern": "three_black_crows", "bias": "bearish"}

    return {"pattern": "none", "bias": "neutral"}


# ---------- Support / resistance ----------

def _find_pivots(values: np.ndarray, lookback: int = 3) -> list[int]:
    """Indexes where value is the local max/min vs `lookback` neighbours on each side."""
    pivots = []
    for i in range(lookback, len(values) - lookback):
        window = values[i - lookback:i + lookback + 1]
        if values[i] == window.max() or values[i] == window.min():
            pivots.append(i)
    return pivots


def detect_support_resistance(df: pd.DataFrame, current_price: float, lookback: int = 3) -> dict:
    """Find nearest support (below) and resistance (above) from recent swing pivots.
    Clusters nearby pivots within 0.3% into a single zone."""
    if len(df) < 20:
        return {"support": None, "resistance": None, "support_dist_pct": None, "resistance_dist_pct": None}

    highs = df["High"].values
    lows = df["Low"].values

    pivot_highs = [float(highs[i]) for i in _find_pivots(highs, lookback)]
    pivot_lows = [float(lows[i]) for i in _find_pivots(lows, lookback)]

    # Cluster levels within 0.3%
    def cluster(levels, tol=0.003):
        if not levels:
            return []
        levels = sorted(levels)
        clusters = [[levels[0]]]
        for lv in levels[1:]:
            if abs(lv - clusters[-1][-1]) / clusters[-1][-1] < tol:
                clusters[-1].append(lv)
            else:
                clusters.append([lv])
        return [sum(c) / len(c) for c in clusters]

    res_levels = [lv for lv in cluster(pivot_highs) if lv > current_price]
    sup_levels = [lv for lv in cluster(pivot_lows) if lv < current_price]

    nearest_res = min(res_levels) if res_levels else None
    nearest_sup = max(sup_levels) if sup_levels else None

    return {
        "support": round(nearest_sup, 2) if nearest_sup else None,
        "resistance": round(nearest_res, 2) if nearest_res else None,
        "support_dist_pct": round((current_price - nearest_sup) / current_price * 100, 2) if nearest_sup else None,
        "resistance_dist_pct": round((nearest_res - current_price) / current_price * 100, 2) if nearest_res else None,
    }


# ---------- RSI divergence ----------

def detect_rsi_divergence(df: pd.DataFrame, lookback: int = 20) -> dict:
    """Detect bullish / bearish RSI divergence over the last `lookback` bars.
    Requires df to already have an 'rsi' column."""
    if "rsi" not in df.columns or len(df) < lookback:
        return {"divergence": "none"}

    recent = df.iloc[-lookback:]
    closes = recent["Close"].values
    rsi = recent["rsi"].values

    if np.isnan(rsi).all():
        return {"divergence": "none"}

    # Compare first vs last third of the window
    third = lookback // 3
    early_low_idx = int(np.nanargmin(closes[:third]))
    late_low_idx = int(np.nanargmin(closes[-third:])) + (lookback - third)
    early_high_idx = int(np.nanargmax(closes[:third]))
    late_high_idx = int(np.nanargmax(closes[-third:])) + (lookback - third)

    # Bullish divergence: price lower low, RSI higher low
    if (closes[late_low_idx] < closes[early_low_idx]
            and rsi[late_low_idx] > rsi[early_low_idx]):
        return {"divergence": "bullish"}

    # Bearish divergence: price higher high, RSI lower high
    if (closes[late_high_idx] > closes[early_high_idx]
            and rsi[late_high_idx] < rsi[early_high_idx]):
        return {"divergence": "bearish"}

    return {"divergence": "none"}


# ---------- Multi-timeframe confluence ----------

def get_higher_timeframe_trend(ticker: str) -> dict:
    """Hourly trend snapshot — fills in the timeframe between 5m execution and daily macro."""
    try:
        df = _flat(yf.download(ticker, period="5d", interval="1h", progress=False, auto_adjust=True))
        df.dropna(inplace=True)
        if len(df) < 20:
            return {"hourly_trend": "unknown"}
        close = df["Close"]
        sma20 = float(close.rolling(20).mean().iloc[-1])
        current = float(close.iloc[-1])
        slope = (float(close.iloc[-1]) - float(close.iloc[-5])) / float(close.iloc[-5])
        if current > sma20 and slope > 0.003:
            return {"hourly_trend": "up"}
        if current < sma20 and slope < -0.003:
            return {"hourly_trend": "down"}
        return {"hourly_trend": "sideways"}
    except Exception:
        return {"hourly_trend": "unknown"}


def confluence_score(daily_trend: str, hourly_trend: str, candle_bias: str,
                      divergence: str) -> dict:
    """Combine the structural reads into a single confluence label so Groq
    has a clean summary to weight its decision against."""
    bull_signals = 0
    bear_signals = 0
    if daily_trend == "up": bull_signals += 1
    if daily_trend == "down": bear_signals += 1
    if hourly_trend == "up": bull_signals += 1
    if hourly_trend == "down": bear_signals += 1
    if candle_bias == "bullish": bull_signals += 1
    if candle_bias == "bearish": bear_signals += 1
    if divergence == "bullish": bull_signals += 1
    if divergence == "bearish": bear_signals += 1

    if bull_signals >= 3 and bear_signals == 0:
        verdict = "strong_bull_confluence"
    elif bear_signals >= 3 and bull_signals == 0:
        verdict = "strong_bear_confluence"
    elif bull_signals > bear_signals:
        verdict = "mild_bull_lean"
    elif bear_signals > bull_signals:
        verdict = "mild_bear_lean"
    else:
        verdict = "mixed_signals"

    return {
        "confluence": verdict,
        "bull_signals": bull_signals,
        "bear_signals": bear_signals,
    }


# ---------- The one function the agent calls ----------

def read_chart(ticker: str, df_with_indicators: pd.DataFrame, current_price: float,
                daily_trend: str) -> dict:
    """One-stop chart read for the market agent. Returns a flat dict ready to
    drop into the indicators payload sent to Groq."""
    candle = detect_candlestick_pattern(df_with_indicators)
    sr = detect_support_resistance(df_with_indicators, current_price)
    div = detect_rsi_divergence(df_with_indicators)
    htf = get_higher_timeframe_trend(ticker)
    conf = confluence_score(daily_trend, htf["hourly_trend"], candle["bias"], div["divergence"])
    return {
        "candle_pattern": candle["pattern"],
        "candle_bias": candle["bias"],
        "support": sr["support"],
        "resistance": sr["resistance"],
        "support_dist_pct": sr["support_dist_pct"],
        "resistance_dist_pct": sr["resistance_dist_pct"],
        "rsi_divergence": div["divergence"],
        "hourly_trend": htf["hourly_trend"],
        "confluence": conf["confluence"],
        "bull_signals": conf["bull_signals"],
        "bear_signals": conf["bear_signals"],
    }
