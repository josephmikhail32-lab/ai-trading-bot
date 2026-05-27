import yfinance as yf
import pandas as pd
import pandas_ta as ta
from datetime import datetime, timedelta
import feedparser
import requests
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config

# Institutional-grade free news feeds
NEWS_FEEDS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?region=US&lang=en-US",
    "https://feeds.marketwatch.com/marketwatch/marketpulse/",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "https://feeds.reuters.com/reuters/businessNews",
    "https://feeds.a.dj.com/rss/RSSMarketsMain.xml",  # WSJ Markets
]


def _flat(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def get_price(ticker: str, period: str = "1d", interval: str = "5m") -> pd.DataFrame:
    df = _flat(yf.download(ticker, period=period, interval=interval, progress=False, auto_adjust=True))
    df.dropna(inplace=True)
    return df


def get_daily(ticker: str, period: str = "1y") -> pd.DataFrame:
    df = _flat(yf.download(ticker, period=period, interval="1d", progress=False, auto_adjust=True))
    df.dropna(inplace=True)
    return df


def get_indicators(df: pd.DataFrame) -> pd.DataFrame:
    close = df["Close"].squeeze()
    df = df.copy()
    df["rsi"] = ta.rsi(close, length=14)
    macd = ta.macd(close)
    if macd is not None:
        df["macd"] = macd.iloc[:, 0]
        df["macd_signal"] = macd.iloc[:, 1]
    bb = ta.bbands(close, length=20)
    if bb is not None:
        df["bb_upper"] = bb.iloc[:, 0]
        df["bb_mid"] = bb.iloc[:, 1]
        df["bb_lower"] = bb.iloc[:, 2]
    df["vwap"] = ta.vwap(df["High"].squeeze(), df["Low"].squeeze(), close, df["Volume"].squeeze())
    return df


def get_gap_pct(ticker: str) -> float:
    df = _flat(yf.download(ticker, period="2d", interval="1d", progress=False, auto_adjust=True))
    if len(df) < 2:
        return 0.0
    prev_close = float(df["Close"].iloc[-2])
    today_open = float(df["Open"].iloc[-1])
    return (today_open - prev_close) / prev_close * 100


def get_futures_data() -> dict:
    futures = {
        "ES": _flat(yf.download("ES=F", period="2d", interval="1d", progress=False, auto_adjust=True)),
        "NQ": _flat(yf.download("NQ=F", period="2d", interval="1d", progress=False, auto_adjust=True)),
    }
    result = {}
    for name, df in futures.items():
        if len(df) >= 2:
            result[name] = {
                "prev_close": float(df["Close"].iloc[-2]),
                "last": float(df["Close"].iloc[-1]),
                "change_pct": float((df["Close"].iloc[-1] - df["Close"].iloc[-2]) / df["Close"].iloc[-2] * 100),
            }
    return result


def get_btc_price() -> dict:
    df = _flat(yf.download("BTC-USD", period="2d", interval="15m", progress=False, auto_adjust=True))
    if df.empty:
        return {}
    last = df.iloc[-1]
    return {
        "price": float(last["Close"]),
        "volume": float(last["Volume"]),
        "timestamp": str(df.index[-1]),
    }


def get_news_headlines(max_items: int = 25) -> list[dict]:
    headlines = []
    per_feed = max(3, max_items // len(NEWS_FEEDS))
    for feed_url in NEWS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            for entry in feed.entries[:per_feed]:
                headlines.append({
                    "title": entry.get("title", ""),
                    "summary": entry.get("summary", "")[:300],
                    "published": entry.get("published", ""),
                    "source": feed.feed.get("title", feed_url),
                })
        except Exception:
            continue
    return headlines[:max_items]


def get_vix() -> dict:
    try:
        df = _flat(yf.download("^VIX", period="5d", interval="1d", progress=False, auto_adjust=True))
        if df.empty:
            return {}
        last = float(df["Close"].iloc[-1])
        prev = float(df["Close"].iloc[-2]) if len(df) >= 2 else last
        return {
            "vix": round(last, 2),
            "change": round(last - prev, 2),
            "fear_level": "extreme_fear" if last > 30 else "fear" if last > 20 else "neutral" if last > 15 else "greed",
        }
    except Exception:
        return {}


def get_macro_context() -> dict:
    fred_key = config.FRED_API_KEY
    macro = {}

    # Always get VIX — no key needed
    macro["vix"] = get_vix()

    # 10-year treasury yield (proxy for rates sentiment)
    try:
        tnx = _flat(yf.download("^TNX", period="5d", interval="1d", progress=False, auto_adjust=True))
        if not tnx.empty:
            macro["ten_year_yield"] = round(float(tnx["Close"].iloc[-1]), 3)
    except Exception:
        pass

    # Dollar index (DXY)
    try:
        dxy = _flat(yf.download("DX-Y.NYB", period="5d", interval="1d", progress=False, auto_adjust=True))
        if not dxy.empty:
            macro["dxy"] = round(float(dxy["Close"].iloc[-1]), 2)
    except Exception:
        pass

    if not fred_key:
        return macro

    # FRED series: Fed Funds Rate, CPI YoY, Unemployment
    fred_series = {
        "fed_funds_rate": "FEDFUNDS",
        "cpi_yoy": "CPIAUCSL",
        "unemployment": "UNRATE",
    }
    for label, series_id in fred_series.items():
        try:
            url = (
                f"https://api.stlouisfed.org/fred/series/observations"
                f"?series_id={series_id}&api_key={fred_key}&file_type=json&limit=1&sort_order=desc"
            )
            resp = requests.get(url, timeout=8)
            data = resp.json()
            obs = data.get("observations", [])
            if obs:
                macro[label] = float(obs[0]["value"])
        except Exception:
            pass

    return macro


def get_insider_trades(limit: int = 10) -> list[dict]:
    try:
        url = "https://openinsider.com/screener?s=&o=&pl=&ph=&ll=&lh=&fd=7&fdr=&td=0&tdr=&fdlyl=&fdlyh=&daysago=&xp=1&vl=100&vh=&ocl=&och=&sic1=-1&sicl=100&sich=9999&grp=0&nfl=&nfh=&nil=&nih=&nol=&noh=&v2l=&v2h=&oc2l=&oc2h=&sortcol=0&cnt=20&Action=1"
        resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        rows = []
        from html.parser import HTMLParser

        class TableParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_td = False
                self.current_row = []
                self.all_rows = []
                self.cell_text = ""

            def handle_starttag(self, tag, attrs):
                if tag == "td":
                    self.in_td = True
                    self.cell_text = ""
                elif tag == "tr" and self.current_row:
                    self.all_rows.append(self.current_row)
                    self.current_row = []

            def handle_endtag(self, tag):
                if tag == "td":
                    self.in_td = False
                    self.current_row.append(self.cell_text.strip())

            def handle_data(self, data):
                if self.in_td:
                    self.cell_text += data

        parser = TableParser()
        parser.feed(resp.text)

        for row in parser.all_rows[1:limit + 1]:
            if len(row) >= 8:
                rows.append({
                    "date": row[1] if len(row) > 1 else "",
                    "ticker": row[3] if len(row) > 3 else "",
                    "insider": row[5] if len(row) > 5 else "",
                    "trade_type": row[6] if len(row) > 6 else "",
                    "value": row[10] if len(row) > 10 else "",
                })
        return rows
    except Exception:
        return []


def get_earnings_calendar() -> list[dict]:
    try:
        import yfinance as yf
        # Pull upcoming earnings for major tickers
        tickers = ["AAPL", "MSFT", "NVDA", "TSLA", "META", "GOOGL", "AMZN", "AMD"]
        upcoming = []
        for t in tickers:
            try:
                info = yf.Ticker(t).calendar
                if info is not None and not info.empty:
                    upcoming.append({"ticker": t, "earnings_date": str(info.columns[0].date())})
            except Exception:
                pass
        return upcoming
    except Exception:
        return []


def get_opening_range(ticker: str) -> dict | None:
    """First 5 minutes of the regular session (9:30–9:35 ET).
    yfinance 1m bars come back tz-aware (usually UTC). We convert to ET
    so the window matches the actual cash session regardless of the host's TZ."""
    import pytz
    df = get_price(ticker, period="1d", interval="1m")
    if df.empty:
        return None
    et = pytz.timezone(config.MARKET_TZ)
    now_et = datetime.now(et)
    open_time = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
    end_time = open_time + timedelta(minutes=5)
    idx = df.index
    if idx.tz is None:
        idx_et = idx.tz_localize("UTC").tz_convert(et)
    else:
        idx_et = idx.tz_convert(et)
    mask = (idx_et >= open_time) & (idx_et < end_time)
    orb = df.loc[mask]
    if orb.empty:
        return None
    return {
        "high": float(orb["High"].max()),
        "low": float(orb["Low"].min()),
        "range": float(orb["High"].max() - orb["Low"].min()),
    }


def account_value(trading_client) -> float:
    account = trading_client.get_account()
    return float(account.portfolio_value)
