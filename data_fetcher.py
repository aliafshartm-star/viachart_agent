"""Binance market-data access for ViaChart.

Public endpoints only. Futures data is used for analysis; all trade ideas remain SPOT.
"""
from __future__ import annotations

import logging
import time
from typing import Any

import requests

log = logging.getLogger(__name__)
SPOT_API = "https://data-api.binance.vision/api/v3"
FUTURES_API = "https://fapi.binance.com"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "ViaChart/2.0 market-data research"})
_CACHE: dict[str, tuple[float, Any]] = {}


def _get(url: str, params: dict | None = None, timeout: int = 12):
    response = SESSION.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    return response.json()


def _cached(key: str, ttl: int, loader):
    now = time.time()
    item = _CACHE.get(key)
    if item and now - item[0] < ttl:
        return item[1]
    value = loader()
    _CACHE[key] = (now, value)
    return value


def get_top_symbols(limit: int | None = 150, min_quote_volume: float = 5_000_000) -> list[dict]:
    """Return liquid, currently tradable Binance Spot USDT pairs, ranked by quote volume."""
    try:
        info = _cached("spot_exchange_info", 3600, lambda: _get(f"{SPOT_API}/exchangeInfo"))
        tickers = _cached("spot_ticker_24h", 45, lambda: _get(f"{SPOT_API}/ticker/24hr"))
        tradable = {
            s["symbol"] for s in info.get("symbols", [])
            if s.get("status") == "TRADING"
            and s.get("isSpotTradingAllowed", True)
            and s.get("quoteAsset") == "USDT"
            and s.get("quoteOrderQtyMarketAllowed", True) is not False
        }
        excluded_suffixes = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
        rows = []
        for t in tickers:
            symbol = t.get("symbol", "")
            if symbol not in tradable or symbol.endswith(excluded_suffixes):
                continue
            quote_volume = float(t.get("quoteVolume", 0) or 0)
            if quote_volume < min_quote_volume:
                continue
            rows.append({
                "symbol": symbol,
                "price": float(t.get("lastPrice", 0) or 0),
                "change_24h": float(t.get("priceChangePercent", 0) or 0),
                "volume_24h": quote_volume,
                "trades_24h": int(t.get("count", 0) or 0),
                "bid": float(t.get("bidPrice", 0) or 0),
                "ask": float(t.get("askPrice", 0) or 0),
            })
        rows.sort(key=lambda x: x["volume_24h"], reverse=True)
        return rows if limit is None else rows[:limit]
    except Exception as exc:
        log.exception("Failed to fetch Spot universe: %s", exc)
        return []


def get_klines(symbol: str, interval: str = "1h", limit: int = 250) -> list[dict]:
    """Spot candles with quote volume, trade count and taker-buy volume."""
    try:
        data = _get(f"{SPOT_API}/klines", {"symbol": symbol, "interval": interval, "limit": min(limit, 1000)})
        now_ms = int(time.time() * 1000)
        # Exclude the still-forming candle to avoid acting on incomplete volume/price.
        data = [c for c in data if int(c[6]) < now_ms]
        return [{
            "time": int(c[0]), "open": float(c[1]), "high": float(c[2]),
            "low": float(c[3]), "close": float(c[4]), "volume": float(c[5]),
            "close_time": int(c[6]), "quote_volume": float(c[7]),
            "trades": int(c[8]), "taker_buy_base": float(c[9]),
            "taker_buy_quote": float(c[10]),
        } for c in data]
    except Exception as exc:
        log.warning("Klines unavailable for %s: %s", symbol, exc)
        return []


def get_futures_snapshot(symbol: str, period: str = "1h") -> dict:
    """Collect public USD-M Futures context. Missing derivatives data stays None."""
    result = {
        "available": False, "open_interest": None, "oi_change_pct": None,
        "funding_rate": None, "long_short_ratio": None,
        "short_account": None, "taker_buy_sell_ratio": None,
        "taker_buy_volume": None, "taker_sell_volume": None,
        "timestamp": int(time.time() * 1000),
        "liquidations": get_recent_liquidations(symbol, minutes=60),
    }
    try:
        oi = _get(f"{FUTURES_API}/fapi/v1/openInterest", {"symbol": symbol})
        result["open_interest"] = float(oi["openInterest"])
        result["available"] = True
    except Exception as exc:
        log.debug("No Futures OI for %s: %s", symbol, exc)

    try:
        hist = _get(f"{FUTURES_API}/futures/data/openInterestHist", {
            "symbol": symbol, "period": period, "limit": 3,
        })
        if len(hist) >= 2:
            old = float(hist[-2]["sumOpenInterestValue"])
            new = float(hist[-1]["sumOpenInterestValue"])
            if old > 0:
                result["oi_change_pct"] = (new / old - 1) * 100
    except Exception as exc:
        log.debug("No OI history for %s: %s", symbol, exc)

    try:
        premium = _get(f"{FUTURES_API}/fapi/v1/premiumIndex", {"symbol": symbol})
        result["funding_rate"] = float(premium.get("lastFundingRate"))
    except Exception as exc:
        log.debug("No funding for %s: %s", symbol, exc)

    try:
        ratios = _get(f"{FUTURES_API}/futures/data/globalLongShortAccountRatio", {
            "symbol": symbol, "period": period, "limit": 2,
        })
        if ratios:
            result["long_short_ratio"] = float(ratios[-1]["longShortRatio"])
            result["short_account"] = float(ratios[-1]["shortAccount"])
    except Exception as exc:
        log.debug("No L/S ratio for %s: %s", symbol, exc)

    try:
        taker = _get(f"{FUTURES_API}/futures/data/takerlongshortRatio", {
            "symbol": symbol, "period": period, "limit": 2,
        })
        if taker:
            result["taker_buy_sell_ratio"] = float(taker[-1]["buySellRatio"])
            result["taker_buy_volume"] = float(taker[-1]["buyVol"])
            result["taker_sell_volume"] = float(taker[-1]["sellVol"])
    except Exception as exc:
        log.debug("No taker ratio for %s: %s", symbol, exc)
    return result


def get_futures_24h_tickers() -> dict[str, dict]:
    """Bulk futures tickers, useful for checking derivatives contract availability."""
    try:
        rows = _cached("futures_24h", 45, lambda: _get(f"{FUTURES_API}/fapi/v1/ticker/24hr"))
        return {r["symbol"]: r for r in rows}
    except Exception as exc:
        log.warning("Futures ticker request failed: %s", exc)
        return {}


def get_fear_greed_index() -> dict:
    try:
        data = _get("https://api.alternative.me/fng/", timeout=10)
        item = data["data"][0]
        return {"value": int(item["value"]), "label": item["value_classification"]}
    except Exception as exc:
        log.warning("Fear & Greed unavailable: %s", exc)
        return {"value": None, "label": "Unavailable"}


if __name__ == "__main__":
    universe = get_top_symbols(limit=5)
    print("Spot universe:", [x["symbol"] for x in universe])
    if universe:
        symbol = universe[0]["symbol"]
        print("Sample candles:", len(get_klines(symbol, "1h", 5)))
        print("Futures snapshot:", get_futures_snapshot(symbol))

# Public force-order stream: useful but not a complete market-wide liquidation tape.
_LIQUIDATION_THREAD = None
_LIQUIDATION_DB = "state/liquidations.sqlite3"


def _save_liquidation_event(event: dict):
    import os
    import sqlite3
    os.makedirs(os.path.dirname(_LIQUIDATION_DB), exist_ok=True)
    conn = sqlite3.connect(_LIQUIDATION_DB)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS liquidations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, event_time INTEGER NOT NULL,
            symbol TEXT NOT NULL, side TEXT, price REAL, quantity REAL,
            quote_value REAL, order_status TEXT, raw_json TEXT
        )""")
        import json
        conn.execute("INSERT INTO liquidations(event_time,symbol,side,price,quantity,quote_value,order_status,raw_json) VALUES(?,?,?,?,?,?,?,?)", (
            int(event.get("time", 0)), event.get("symbol", ""), event.get("side"),
            event.get("price"), event.get("quantity"), event.get("quote_value"),
            event.get("status"), json.dumps(event, ensure_ascii=False),
        ))
        conn.commit()
    finally:
        conn.close()


def get_recent_liquidations(symbol: str, minutes: int = 60) -> dict:
    """Summarize locally captured public force-order events; empty means unavailable/no events."""
    import os
    import sqlite3
    if not os.path.exists(_LIQUIDATION_DB):
        return {"available": False, "buy_quote": 0.0, "sell_quote": 0.0, "events": 0}
    cutoff = int((time.time() - minutes * 60) * 1000)
    try:
        conn = sqlite3.connect(_LIQUIDATION_DB)
        rows = conn.execute("SELECT side, SUM(quote_value), COUNT(*) FROM liquidations WHERE symbol=? AND event_time>=? GROUP BY side", (symbol, cutoff)).fetchall()
        conn.close()
        result = {"available": True, "buy_quote": 0.0, "sell_quote": 0.0, "events": 0}
        for side, quote, count in rows:
            if side == "BUY": result["buy_quote"] = float(quote or 0)
            elif side == "SELL": result["sell_quote"] = float(quote or 0)
            result["events"] += int(count or 0)
        return result
    except Exception as exc:
        log.warning("Liquidation history read failed: %s", exc)
        return {"available": False, "buy_quote": 0.0, "sell_quote": 0.0, "events": 0}


def start_liquidation_stream():
    """Start Binance's public all-market forceOrder stream in a daemon thread."""
    global _LIQUIDATION_THREAD
    if _LIQUIDATION_THREAD and _LIQUIDATION_THREAD.is_alive():
        return True
    try:
        import json
        import websocket
        import threading

        def run_stream():
            def on_message(_ws, message):
                try:
                    payload = json.loads(message)
                    order = payload.get("o", {})
                    price = float(order.get("ap") or order.get("p") or 0)
                    qty = float(order.get("q") or 0)
                    event = {
                        "time": int(payload.get("E", order.get("T", 0))),
                        "symbol": order.get("s", ""), "side": order.get("S"),
                        "price": price, "quantity": qty, "quote_value": price * qty,
                        "status": order.get("X"),
                    }
                    if event["symbol"] and event["time"]:
                        _save_liquidation_event(event)
                except Exception as exc:
                    log.debug("Bad liquidation event: %s", exc)

            while True:
                try:
                    ws = websocket.WebSocketApp(
                        "wss://fstream.binance.com/ws/!forceOrder@arr",
                        on_message=on_message,
                        on_error=lambda _ws, err: log.warning("Liquidation stream error: %s", err),
                    )
                    ws.run_forever(ping_interval=20, ping_timeout=10)
                except Exception as exc:
                    log.warning("Liquidation stream reconnecting: %s", exc)
                time.sleep(5)

        _LIQUIDATION_THREAD = threading.Thread(target=run_stream, name="viachart-liquidations", daemon=True)
        _LIQUIDATION_THREAD.start()
        return True
    except ImportError:
        log.warning("websocket-client is not installed; liquidation stream disabled")
        return False
