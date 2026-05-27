"""
Market regime classification.

Idea swiped from a forex influencer pitch (Cornflow): markets cycle through
trending, ranging, and volatile regimes, and different strategies suit
different regimes. Running mean reversion in a strong trend bleeds money;
running breakout/ORB in a tight range bleeds money on whipsaws.

This module classifies the current SPY regime once per market_agent cycle
and exposes a `should_run_strategy(strategy, regime)` filter that suppresses
strategies poorly matched to the current condition.

Regime is one of:
  - "trending_up"   : ADX > 25, EMA20 > EMA50, price > EMA20
  - "trending_down" : ADX > 25, EMA20 < EMA50, price < EMA20
  - "volatile"      : ATR / 20d-avg-ATR > 1.5 OR VIX > 25
  - "ranging"       : default
"""
import time
import yfinance as yf

_CACHE: dict = {}
_TTL = 300  # 5 min — regime is slow-moving


def _flat(df):
    if hasattr(df.columns, "get_level_values"):
        df.columns = df.columns.get_level_values(0)
    return df


def _ema(series, period):
    return series.ewm(span=period, adjust=False).mean()


def _atr(high, low, close, period=14):
    prev_close = close.shift(1)
    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = tr1.combine(tr2, max).combine(tr3, max)
    return tr.rolling(period).mean()


def _adx(high, low, close, period=14):
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = _atr(high, low, close, period=1)
    atr = tr.rolling(period).mean()
    plus_di = 100 * (plus_dm.rolling(period).mean() / atr.replace(0, 1e-9))
    minus_di = 100 * (minus_dm.rolling(period).mean() / atr.replace(0, 1e-9))
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
    return dx.rolling(period).mean()


def detect_regime(symbol: str = "SPY", vix_level: float | None = None) -> dict:
    """Returns {regime, adx, atr_ratio, ema20, ema50, last, reason}."""
    cache_key = f"{symbol}|{round(vix_level or 0, 1)}"
    now = time.time()
    cached = _CACHE.get(cache_key)
    if cached and now - cached["t"] < _TTL:
        return {k: v for k, v in cached.items() if k != "t"}

    try:
        df = _flat(yf.download(symbol, period="60d", interval="1d",
                               progress=False, auto_adjust=True))
        if df.empty or len(df) < 30:
            return {"regime": "unknown", "reason": "not enough data"}

        close = df["Close"]
        high = df["High"]
        low = df["Low"]
        last = float(close.iloc[-1])
        ema20 = float(_ema(close, 20).iloc[-1])
        ema50 = float(_ema(close, 50).iloc[-1])
        atr14 = float(_atr(high, low, close, 14).iloc[-1])
        atr_avg = float(_atr(high, low, close, 14).rolling(20).mean().iloc[-1])
        atr_ratio = round(atr14 / atr_avg, 2) if atr_avg else 1.0
        adx = float(_adx(high, low, close, 14).iloc[-1])

        if vix_level is not None and vix_level >= 25:
            regime, reason = "volatile", f"VIX={vix_level}"
        elif atr_ratio >= 1.5:
            regime, reason = "volatile", f"ATR ratio={atr_ratio}"
        elif adx >= 25:
            if ema20 > ema50 and last > ema20:
                regime, reason = "trending_up", f"ADX={adx:.1f}, price>EMA20>EMA50"
            elif ema20 < ema50 and last < ema20:
                regime, reason = "trending_down", f"ADX={adx:.1f}, price<EMA20<EMA50"
            else:
                regime, reason = "ranging", f"ADX={adx:.1f} but EMA cross unclear"
        else:
            regime, reason = "ranging", f"ADX={adx:.1f}<25, ATR ratio={atr_ratio}"

        result = {
            "regime": regime,
            "adx": round(adx, 1),
            "atr_ratio": atr_ratio,
            "ema20": round(ema20, 2),
            "ema50": round(ema50, 2),
            "last": round(last, 2),
            "vix": vix_level,
            "reason": reason,
        }
        _CACHE[cache_key] = {"t": now, **result}
        return result
    except Exception as e:
        return {"regime": "unknown", "reason": f"detect failed: {e}"}


# Affinity matrix — which strategies make sense in which regime.
# True = fire normally, False = suppress (skip even if signal present).
_AFFINITY = {
    "trending_up":   {"orb": True,  "gap_fill": True,  "vwap_bounce": True,  "vwap_rejection": False, "rsi_mean_reversion": False},
    "trending_down": {"orb": True,  "gap_fill": True,  "vwap_bounce": False, "vwap_rejection": True,  "rsi_mean_reversion": False},
    "ranging":       {"orb": False, "gap_fill": False, "vwap_bounce": True,  "vwap_rejection": True,  "rsi_mean_reversion": True},
    "volatile":      {"orb": True,  "gap_fill": True,  "vwap_bounce": False, "vwap_rejection": False, "rsi_mean_reversion": False},
    "unknown":       {"orb": True,  "gap_fill": True,  "vwap_bounce": True,  "vwap_rejection": True,  "rsi_mean_reversion": True},
}


def should_run_strategy(strategy: str, regime: str) -> bool:
    """True if this strategy is appropriate for the current regime."""
    return _AFFINITY.get(regime, _AFFINITY["unknown"]).get(strategy, True)
