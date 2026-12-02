"""ViaChart v4 runner: broad Spot scan, independent setup paths, selective alerts."""
import asyncio
import logging
import os
import sys
import time

from data_fetcher import get_top_symbols, get_klines, get_futures_snapshot, start_liquidation_stream
from pump_detector import candles_to_df, analyze_coin, passes_filters
from chart_generator import generate_chart
from telegram_poster import post_signal, post_early_alert
from signal_history import add_signal, add_alert, get_all_signals, update_result
from signal_brain import should_send

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger(__name__)

TOP_SCAN = int(os.getenv("VIACHART_TOP_SCAN", "100"))
INTERVAL = os.getenv("VIACHART_INTERVAL", "1h")
KLINE_LIMIT = int(os.getenv("VIACHART_KLINE_LIMIT", "250"))
EARLY_ALERT_SCORE = int(os.getenv("VIACHART_EARLY_SCORE", "65"))
ENTRY_SCORE = int(os.getenv("VIACHART_ENTRY_SCORE", "72"))
SEND_DELAY = float(os.getenv("VIACHART_SEND_DELAY", "2"))


def analyze_all(limit=TOP_SCAN):
    log.info("Starting scan of up to %s liquid Spot USDT pairs", limit)
    symbols = get_top_symbols(limit=limit)
    if not symbols:
        log.error("No Spot symbols received")
        return []
    btc_candles = get_klines("BTCUSDT", INTERVAL, KLINE_LIMIT)
    btc_df = candles_to_df(btc_candles) if btc_candles else None
    results = []
    for index, ticker in enumerate(symbols, 1):
        symbol = ticker["symbol"]
        try:
            candles = get_klines(symbol, INTERVAL, KLINE_LIMIT)
            if len(candles) < 60:
                log.info("Skip %s: insufficient candles", symbol)
                continue
            df = candles_to_df(candles)
            # Derivatives context is optional; Spot-only setups remain independently eligible.
            futures = get_futures_snapshot(symbol, period="1h")
            result = analyze_coin(symbol, symbol[:-4].lower(), df, ticker,
                                  btc_df=btc_df, futures_data=futures)
            results.append(result)
            if index % 10 == 0:
                log.info("Scan progress %s/%s", index, len(symbols))
            time.sleep(0.10)
        except Exception as exc:
            log.warning("%s analysis failed: %s", symbol, exc)
    return results


async def run():
    start_liquidation_stream()
    all_results = analyze_all()
    if not all_results:
        log.warning("No coins could be analyzed")
        return

    all_results.sort(key=lambda x: x["score"], reverse=True)
    log.info("Analyzed %s coins", len(all_results))
    for item in all_results[:15]:
        log.info("%s score=%s paths=%s", item["symbol"], item["score"], item["qualified_paths"])

    sent_alerts = sent_entries = 0
    for pick in all_results:
        symbol = pick["symbol"]
        history = get_all_signals(symbol)
        if history:
            update_result(symbol, pick["price"])
            history = get_all_signals(symbol)

        # Early alerts are a separate, non-buy output and have their own cooldown.
        hard_liquidity_ok = pick["volume_24h"] >= 5_000_000 and (pick.get("spread_pct") is None or pick["spread_pct"] <= 0.35)
        entry_ready = pick["score"] >= ENTRY_SCORE and passes_filters(pick)
        if hard_liquidity_ok and not entry_ready and pick["qualified_paths"] and pick["score"] >= EARLY_ALERT_SCORE:
            decision = should_send(symbol, pick, history, kind="EARLY_ALERT")
            if decision["decision"] == "SEND":
                if await post_early_alert(pick):
                    add_alert(symbol, pick); sent_alerts += 1
                    await asyncio.sleep(SEND_DELAY)

        if pick["score"] < ENTRY_SCORE or not passes_filters(pick):
            continue
        decision = should_send(symbol, pick, history, kind="SPOT_ENTRY")
        if decision["decision"] != "SEND":
            continue
        chart = None
        try:
            chart = generate_chart(symbol, INTERVAL, 150, score_data=pick)
        except Exception as exc:
            log.warning("Chart generation failed for %s: %s", symbol, exc)
        if await post_signal(pick, chart):
            add_signal(symbol, pick); sent_entries += 1
            await asyncio.sleep(SEND_DELAY)

    log.info("Cycle complete: %s early alerts, %s Spot entries", sent_alerts, sent_entries)


def main():
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log.info("Stopped by user")
    except Exception:
        log.exception("Fatal ViaChart error")
        sys.exit(1)


if __name__ == "__main__":
    main()
