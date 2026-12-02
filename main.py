"""ViaChart runner: Spot-only entries with evidence-based market interpretation.

Early setups are retained in logs/history only; Telegram receives confirmed Spot buys only.
"""
import asyncio, logging, os, sys, time
from data_fetcher import get_top_symbols, get_klines, get_futures_snapshot, start_liquidation_stream
from pump_detector import candles_to_df, analyze_coin, passes_filters
from chart_generator import generate_chart
from telegram_poster import post_signal
from signal_history import add_signal, get_all_signals, update_result
from signal_brain import should_send

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log=logging.getLogger(__name__)
TOP_SCAN=int(os.getenv("VIACHART_TOP_SCAN","100"))
FUTURES_SHORTLIST=int(os.getenv("VIACHART_FUTURES_SHORTLIST","25"))
INTERVAL=os.getenv("VIACHART_INTERVAL","1h")
KLINE_LIMIT=int(os.getenv("VIACHART_KLINE_LIMIT","250"))
ENTRY_SCORE=int(os.getenv("VIACHART_ENTRY_SCORE","72"))
SEND_DELAY=float(os.getenv("VIACHART_SEND_DELAY","2"))


def analyze_all(limit=TOP_SCAN):
    log.info("Starting Spot scan of up to %s liquid USDT pairs",limit)
    symbols=get_top_symbols(limit=limit)
    if not symbols:
        log.error("No Spot symbols received"); return []
    btc_candles=get_klines("BTCUSDT",INTERVAL,KLINE_LIMIT)
    btc_df=candles_to_df(btc_candles) if btc_candles else None
    prepared=[]
    for i,ticker in enumerate(symbols,1):
        symbol=ticker["symbol"]
        try:
            candles=get_klines(symbol,INTERVAL,KLINE_LIMIT)
            if len(candles)<60:
                log.info("Skip %s: insufficient candles",symbol); continue
            df=candles_to_df(candles)
            result=analyze_coin(symbol,symbol[:-4].lower(),df,ticker,btc_df=btc_df,futures_data={"available":False})
            prepared.append((ticker,df,result))
            if i%10==0: log.info("Spot scan progress %s/%s",i,len(symbols))
            time.sleep(.08)
        except Exception as exc:
            log.warning("%s Spot analysis failed: %s",symbol,exc)
    if not prepared: return []
    by_volume=sorted(prepared,key=lambda x:x[0].get("volume_24h",0),reverse=True)
    by_score=sorted(prepared,key=lambda x:x[2].get("score",0),reverse=True)
    shortlist={x[0]["symbol"] for x in by_volume[:FUTURES_SHORTLIST]}
    shortlist.update(x[0]["symbol"] for x in by_score[:max(8,FUTURES_SHORTLIST//2)])
    results=[]; futures_ok=0
    for ticker,df,_ in prepared:
        symbol=ticker["symbol"]
        futures={"available":False,"contract_available":False}
        if symbol in shortlist:
            try:
                futures=get_futures_snapshot(symbol,period="1h")
                futures_ok+=bool(futures.get("available"))
                time.sleep(.10)
            except Exception as exc: log.warning("Futures context failed for %s: %s",symbol,exc)
        results.append(analyze_coin(symbol,symbol[:-4].lower(),df,ticker,btc_df=btc_df,futures_data=futures))
    log.info("Futures shortlist: %s; usable snapshots: %s",len(shortlist),futures_ok)
    log.info("Analyzed %s coins; setup candidates: %s",len(results),sum(bool(x.get("qualified_paths")) for x in results))
    return results


async def run():
    # This stream is best-effort and only captures events while the process is alive.
    start_liquidation_stream()
    results=analyze_all()
    if not results:
        log.warning("No coins could be analyzed"); return
    results.sort(key=lambda x:x["score"],reverse=True)
    sent=0; entry_eligible=0
    for pick in results:
        symbol=pick["symbol"]
        history=get_all_signals(symbol)
        if history:
            update_result(symbol,pick["price"])
            history=get_all_signals(symbol)
        passes=passes_filters(pick) and pick["score"]>=ENTRY_SCORE
        if passes: entry_eligible+=1
        if not passes:
            # Keep diagnostics in the run log, never publish an unconfirmed setup.
            if pick.get("qualified_paths"):
                failed=[k for k,v in pick.get("entry_checks",{}).items() if not v]
                log.info("No buy for %s score=%s paths=%s failed_checks=%s positioning=%s",
                         symbol,pick["score"],pick["qualified_paths"],failed,
                         pick.get("market_positioning",{}).get("label"))
            continue
        decision=should_send(symbol,pick,history,kind="SPOT_ENTRY")
        if decision["decision"]!="SEND":
            log.info("Skip duplicate %s: %s",symbol,decision.get("reason")); continue
        chart=None
        try: chart=generate_chart(symbol,INTERVAL,150,score_data=pick)
        except Exception as exc: log.warning("Chart generation failed for %s: %s",symbol,exc)
        if await post_signal(pick,chart):
            add_signal(symbol,pick); sent+=1
            await asyncio.sleep(SEND_DELAY)
    squeeze=sum("short_squeeze" in x.get("qualified_paths",[]) for x in results)
    demand=sum("demand_volume" in x.get("qualified_paths",[]) for x in results)
    log.info("Funnel: analyzed=%s squeeze_candidates=%s buy_pressure_candidates=%s entry_eligible=%s sent_confirmed_buys=%s",
             len(results),squeeze,demand,entry_eligible,sent)
    log.info("Cycle complete: %s confirmed Spot buy signals; no Early Alerts are sent",sent)


def main():
    try: asyncio.run(run())
    except KeyboardInterrupt: log.info("Stopped by user")
    except Exception:
        log.exception("Fatal ViaChart error"); sys.exit(1)

if __name__=="__main__": main()
