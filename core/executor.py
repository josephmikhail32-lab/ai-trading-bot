from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (
    MarketOrderRequest, LimitOrderRequest, StopLossRequest, TakeProfitRequest,
    GetAssetsRequest
)
from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass, AssetClass, AssetStatus
from alpaca.data.historical import CryptoHistoricalDataClient
from alpaca.data.requests import CryptoLatestTradeRequest, CryptoBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from datetime import datetime, timedelta
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import config
from core.state import log, log_trade, get_today_pnl, set_halt, is_halted
from core import alerts
from core.market_data import account_value

_trading_client = None


def get_client() -> TradingClient:
    global _trading_client
    if _trading_client is None:
        _trading_client = TradingClient(
            api_key=config.ALPACA_KEY,
            secret_key=config.ALPACA_SECRET,
            paper=config.PAPER_MODE,
        )
    return _trading_client


def _check_daily_loss_halt(agent: str) -> bool:
    if is_halted():
        log(agent, "Halted — daily loss limit already triggered", "WARN")
        return True
    client = get_client()
    acct_val = account_value(client)
    daily_pnl = get_today_pnl()
    if acct_val > 0 and daily_pnl / acct_val < -config.DAILY_LOSS_LIMIT_PCT:
        reason = f"Daily loss {daily_pnl:.2f} exceeds {config.DAILY_LOSS_LIMIT_PCT*100:.0f}% limit"
        set_halt(reason)
        log(agent, reason, "ERROR")
        alerts.halt_alert(reason)
        return True
    return False


def calc_shares(ticker: str, price: float, agent: str, size_multiplier: float = 1.0) -> int:
    client = get_client()
    acct_val = account_value(client)
    position_dollars = acct_val * config.MAX_POSITION_PCT * max(0.1, min(1.0, size_multiplier))
    shares = int(position_dollars / price)
    return max(1, shares)


def market_buy(agent: str, ticker: str, price: float, size_multiplier: float = 1.0,
                stop_pct: float = None, target_pct: float = None) -> dict | None:
    """Place a market buy. If stop_pct and target_pct are given, submit as a bracket order
    so the stop and target live on Alpaca's side and survive a process crash."""
    if _check_daily_loss_halt(agent):
        return None
    client = get_client()
    qty = calc_shares(ticker, price, agent, size_multiplier)
    try:
        if stop_pct and target_pct:
            stop_price = round(price * (1 - stop_pct / 100), 2)
            target_price = round(price * (1 + target_pct / 100), 2)
            order = client.submit_order(
                MarketOrderRequest(
                    symbol=ticker,
                    qty=qty,
                    side=OrderSide.BUY,
                    time_in_force=TimeInForce.DAY,
                    order_class=OrderClass.BRACKET,
                    take_profit=TakeProfitRequest(limit_price=target_price),
                    stop_loss=StopLossRequest(stop_price=stop_price),
                )
            )
            log_trade(agent, ticker, "BUY", qty, price)
            log(agent, f"BRACKET BUY {qty} {ticker} @ ~${price:.2f} | stop=${stop_price} target=${target_price} | order_id={order.id}")
        else:
            order = client.submit_order(
                MarketOrderRequest(
                    symbol=ticker,
                    qty=qty,
                    side=OrderSide.BUY,
                    time_in_force=TimeInForce.DAY,
                )
            )
            log_trade(agent, ticker, "BUY", qty, price)
            log(agent, f"BUY {qty} {ticker} @ ~${price:.2f} | order_id={order.id}")
        alerts.trade_entry(agent, ticker, "BUY", qty, price)
        return {"order_id": str(order.id), "qty": qty, "ticker": ticker}
    except Exception as e:
        log(agent, f"BUY failed {ticker}: {e}", "ERROR")
        return None


def market_short(agent: str, ticker: str, price: float, size_multiplier: float = 1.0,
                  stop_pct: float = None, target_pct: float = None) -> dict | None:
    """Open a SHORT position. Same bracket pattern as market_buy, but inverted:
    stop is ABOVE entry (protects against the stock going up against us) and
    target is BELOW entry (profit when stock falls).

    Alpaca paper account supports short selling for most stocks. If the symbol
    is hard-to-borrow you'll get an error and we return None — strategies should
    fall back to skipping rather than retrying."""
    if _check_daily_loss_halt(agent):
        return None
    client = get_client()
    qty = calc_shares(ticker, price, agent, size_multiplier)
    try:
        if stop_pct and target_pct:
            # Inverted bracket: stop ABOVE entry, target BELOW entry
            stop_price = round(price * (1 + stop_pct / 100), 2)
            target_price = round(price * (1 - target_pct / 100), 2)
            order = client.submit_order(
                MarketOrderRequest(
                    symbol=ticker,
                    qty=qty,
                    side=OrderSide.SELL,
                    time_in_force=TimeInForce.DAY,
                    order_class=OrderClass.BRACKET,
                    take_profit=TakeProfitRequest(limit_price=target_price),
                    stop_loss=StopLossRequest(stop_price=stop_price),
                )
            )
            log_trade(agent, ticker, "SHORT", qty, price)
            log(agent, f"BRACKET SHORT {qty} {ticker} @ ~${price:.2f} | stop=${stop_price} target=${target_price} | order_id={order.id}")
        else:
            order = client.submit_order(
                MarketOrderRequest(
                    symbol=ticker,
                    qty=qty,
                    side=OrderSide.SELL,
                    time_in_force=TimeInForce.DAY,
                )
            )
            log_trade(agent, ticker, "SHORT", qty, price)
            log(agent, f"SHORT {qty} {ticker} @ ~${price:.2f} | order_id={order.id}")
        alerts.trade_entry(agent, ticker, "SHORT", qty, price)
        return {"order_id": str(order.id), "qty": qty, "ticker": ticker, "side": "short"}
    except Exception as e:
        log(agent, f"SHORT failed {ticker}: {e}", "ERROR")
        return None


def market_sell(agent: str, ticker: str, price: float, qty: float, pnl: float = 0) -> dict | None:
    client = get_client()
    try:
        order = client.submit_order(
            MarketOrderRequest(
                symbol=ticker,
                qty=qty,
                side=OrderSide.SELL,
                time_in_force=TimeInForce.DAY,
            )
        )
        log_trade(agent, ticker, "SELL", qty, price, pnl)
        log(agent, f"SELL {qty} {ticker} @ ~${price:.2f} | pnl=${pnl:.2f} | order_id={order.id}")
        alerts.trade_exit(agent, ticker, qty, price, pnl)
        return {"order_id": str(order.id), "qty": qty, "ticker": ticker}
    except Exception as e:
        log(agent, f"SELL failed {ticker}: {e}", "ERROR")
        return None


def close_all_positions(agent: str):
    client = get_client()
    try:
        client.close_all_positions(cancel_orders=True)
        log(agent, "Closed all positions")
    except Exception as e:
        log(agent, f"close_all_positions failed: {e}", "ERROR")


def close_position(agent: str, ticker: str) -> bool:
    """Close one position, cancelling any open bracket child orders first.
    This is the safe path when exiting early — manually submitting a market_sell
    will fail because the qty is locked by the bracket's stop/target children.

    Alpaca's cancel is async — held_for_orders does not drop instantly. We poll
    the position until available_qty > 0 (or held_for_orders == 0), then close.
    """
    import time
    client = get_client()
    try:
        # Cancel any open orders for this symbol (bracket children)
        from alpaca.trading.requests import GetOrdersRequest
        from alpaca.trading.enums import QueryOrderStatus
        cancelled = 0
        try:
            req = GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[ticker])
            open_orders = client.get_orders(filter=req)
            for o in open_orders:
                try:
                    client.cancel_order_by_id(o.id)
                    cancelled += 1
                except Exception:
                    pass
        except Exception:
            pass

        # Poll until Alpaca releases the shares (up to ~6 seconds). This avoids
        # the "insufficient qty available" race we hit on 2026-05-26.
        if cancelled:
            for _ in range(12):
                time.sleep(0.5)
                try:
                    pos = client.get_open_position(ticker)
                    held = float(getattr(pos, "qty_held_for_orders", 0) or 0)
                    avail = float(pos.qty) - held
                    if avail > 0:
                        break
                except Exception:
                    # If position is already gone, treat as success
                    log(agent, f"Position {ticker} disappeared during cancel-poll — already flat")
                    return True

        # Now close
        client.close_position(ticker)
        log(agent, f"Closed position {ticker} (cancelled {cancelled} open child orders, waited for release)")
        return True
    except Exception as e:
        log(agent, f"close_position failed {ticker}: {e}", "ERROR")
        return False


def get_open_positions() -> list[dict]:
    client = get_client()
    try:
        positions = client.get_all_positions()
        return [
            {
                "ticker": p.symbol,
                "qty": float(p.qty),
                "avg_entry": float(p.avg_entry_price),
                "market_value": float(p.market_value),
                "unrealized_pl": float(p.unrealized_pl),
            }
            for p in positions
        ]
    except Exception as e:
        return []


# ---------- Crypto (BTC/USD via Alpaca) ----------

_crypto_data_client = None


def _crypto_data():
    global _crypto_data_client
    if _crypto_data_client is None:
        _crypto_data_client = CryptoHistoricalDataClient()
    return _crypto_data_client


def get_crypto_bars(symbol: str, timeframe_minutes: int = 15,
                      days_back: int = 5) -> "pd.DataFrame":
    """Fetch OHLCV crypto bars directly from Alpaca. Replaces yfinance for crypto
    so we get authoritative data, no 401s, and full coverage of Alpaca's pair list.

    Returns a DataFrame with columns: Open, High, Low, Close, Volume — index is timestamp,
    timezone-naive. Empty df on failure.
    """
    import pandas as pd
    try:
        if timeframe_minutes >= 60:
            tf = TimeFrame(timeframe_minutes // 60, TimeFrameUnit.Hour)
        else:
            tf = TimeFrame(timeframe_minutes, TimeFrameUnit.Minute)
        req = CryptoBarsRequest(
            symbol_or_symbols=[symbol],
            timeframe=tf,
            start=datetime.utcnow() - timedelta(days=days_back),
        )
        bars = _crypto_data().get_crypto_bars(req)
        df = bars.df
        if df.empty:
            return pd.DataFrame()
        # Alpaca returns a MultiIndex (symbol, timestamp). Drop symbol level.
        if isinstance(df.index, pd.MultiIndex):
            df = df.xs(symbol, level=0)
        # Standardize column names to match yfinance (capitalized)
        df = df.rename(columns={
            "open": "Open", "high": "High", "low": "Low",
            "close": "Close", "volume": "Volume",
        })
        # Drop tz info so chart_reader's time logic is consistent
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        return df[["Open", "High", "Low", "Close", "Volume"]]
    except Exception as e:
        log("executor", f"get_crypto_bars failed {symbol}: {e}", "WARN")
        return pd.DataFrame()


def get_crypto_price(symbol: str = "BTC/USD") -> float | None:
    try:
        req = CryptoLatestTradeRequest(symbol_or_symbols=symbol)
        resp = _crypto_data().get_crypto_latest_trade(req)
        trade = resp.get(symbol)
        return float(trade.price) if trade else None
    except Exception as e:
        log("executor", f"Crypto price fetch failed: {e}", "WARN")
        return None


def crypto_buy(agent: str, symbol: str, price: float, qty: float) -> dict | None:
    if _check_daily_loss_halt(agent):
        return None
    client = get_client()
    try:
        order = client.submit_order(
            MarketOrderRequest(
                symbol=symbol,
                qty=round(qty, 6),
                side=OrderSide.BUY,
                time_in_force=TimeInForce.GTC,
            )
        )
        log_trade(agent, symbol, "BUY", qty, price)
        log(agent, f"BUY {qty:.6f} {symbol} @ ~${price:,.2f} | order_id={order.id}")
        alerts.trade_entry(agent, symbol, "BUY", qty, price)
        return {"order_id": str(order.id), "qty": qty, "symbol": symbol}
    except Exception as e:
        log(agent, f"Crypto BUY failed {symbol}: {e}", "ERROR")
        return None


def crypto_sell(agent: str, symbol: str, price: float, qty: float, pnl: float = 0) -> dict | None:
    client = get_client()
    try:
        order = client.submit_order(
            MarketOrderRequest(
                symbol=symbol,
                qty=round(qty, 6),
                side=OrderSide.SELL,
                time_in_force=TimeInForce.GTC,
            )
        )
        log_trade(agent, symbol, "SELL", qty, price, pnl)
        log(agent, f"SELL {qty:.6f} {symbol} @ ~${price:,.2f} | pnl=${pnl:+.2f} | order_id={order.id}")
        alerts.trade_exit(agent, symbol, qty, price, pnl)
        return {"order_id": str(order.id), "qty": qty, "symbol": symbol}
    except Exception as e:
        log(agent, f"Crypto SELL failed {symbol}: {e}", "ERROR")
        return None


# Stablecoins — pegged to $1, no edge to "trade" them
STABLECOINS = {
    "USDC/USD", "USDT/USD", "USDC", "USDT",
    "DAI/USD", "USDG/USD", "PYUSD/USD", "BUSD/USD",
    "TUSD/USD", "FRAX/USD", "GUSD/USD", "PAX/USD",
}


def list_tradable_cryptos() -> list[str]:
    """Pull every tradable crypto pair from Alpaca. Filters out stablecoins.
    Returns symbols in 'BASE/QUOTE' format."""
    client = get_client()
    try:
        req = GetAssetsRequest(asset_class=AssetClass.CRYPTO, status=AssetStatus.ACTIVE)
        assets = client.get_all_assets(req)
        symbols = []
        for a in assets:
            if not a.tradable:
                continue
            sym = a.symbol  # Alpaca returns like 'BTC/USD' for crypto
            if sym in STABLECOINS:
                continue
            # Only USD-quoted pairs (skip BTC/ETH cross pairs, EUR pairs, etc.)
            if not sym.endswith("/USD"):
                continue
            symbols.append(sym)
        return sorted(symbols)
    except Exception as e:
        log("executor", f"list_tradable_cryptos failed: {e} — falling back to BTC/ETH only", "WARN")
        return ["BTC/USD", "ETH/USD"]


def get_crypto_position(symbol: str = "BTC/USD") -> dict | None:
    """Look up a crypto position from Alpaca. Crypto symbols come back with no slash (e.g. 'BTCUSD')."""
    client = get_client()
    sym_no_slash = symbol.replace("/", "")
    try:
        positions = client.get_all_positions()
        for p in positions:
            if p.symbol == sym_no_slash or p.symbol == symbol:
                return {
                    "symbol": p.symbol,
                    "qty": float(p.qty),
                    "avg_entry": float(p.avg_entry_price),
                    "market_value": float(p.market_value),
                    "unrealized_pl": float(p.unrealized_pl),
                }
        return None
    except Exception:
        return None
