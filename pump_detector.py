"""ViaChart Spot opportunity engine with evidence-based market positioning labels.

Futures data is contextual only. All trade ideas are Spot LONG entries.
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
import numpy as np
import pandas as pd

log = logging.getLogger(__name__)


def candles_to_df(candles):
    df = pd.DataFrame(candles)
    if df.empty:
        return df
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    return df.set_index("time").sort_index()


def _f(v, default=0.0):
    try:
        x = float(v)
        return x if np.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _pct(series, n):
    if len(series) <= n:
        return 0.0
    old = _f(series.iloc[-n-1])
    return (_f(series.iloc[-1]) / old - 1) * 100 if old else 0.0


def _rsi(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100/(1+rs)).fillna(50)


def _atr(df, period=14):
    prev = df.close.shift(1)
    tr = pd.concat([(df.high-df.low), (df.high-prev).abs(), (df.low-prev).abs()], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def _volume_metrics(df):
    quote = df["quote_volume"] if "quote_volume" in df else df.volume * df.close
    base = quote.iloc[-25:-1].median() if len(quote) >= 25 else quote.iloc[:-1].median()
    current = _f(quote.iloc[-1])
    ratio = current / _f(base) if _f(base) > 0 else 0.0
    buy_share = _f(df["taker_buy_quote"].iloc[-1]) / current if "taker_buy_quote" in df and current > 0 else None
    return ratio, buy_share


def _market_regime(btc_df):
    if btc_df is None or len(btc_df) < 30:
        return {"state":"UNKNOWN", "risk_penalty":0, "reason":"داده کافی BTC برای تشخیص وضعیت کلی بازار موجود نیست"}
    change = _pct(btc_df.close, 24)
    ema = btc_df.close.ewm(span=20, adjust=False).mean().iloc[-1]
    price = _f(btc_df.close.iloc[-1])
    if change <= -3 and price < ema:
        return {"state":"RISK_OFF", "risk_penalty":12, "reason":f"بازار کلی پرریسک است؛ BTC در ۲۴ ساعت {change:+.1f}% تغییر کرده و زیر EMA20 است"}
    if change < -1.5:
        return {"state":"CAUTIOUS", "risk_penalty":6, "reason":f"بازار محتاط است؛ BTC در ۲۴ ساعت {change:+.1f}% تغییر کرده"}
    return {"state":"NORMAL", "risk_penalty":0, "reason":f"وضعیت BTC عادی‌تر است ({change:+.1f}% در ۲۴ ساعت)"}


def _short_squeeze_path(df, fut):
    score, reasons, evidence = 0, [], []
    if not fut or not fut.get("available"):
        return score, reasons, {"qualified":False, "data_available":False, "active_squeeze_evidence":False}
    funding, short_share = fut.get("funding_rate"), fut.get("short_account")
    oi_change, taker_ratio = fut.get("oi_change_pct"), fut.get("taker_buy_sell_ratio")
    liq = fut.get("liquidations") or {}
    price_change = _pct(df.close, 4)
    crowded = False
    if funding is not None and _f(funding) <= -0.0002:
        crowded = True; score += 25; evidence.append("negative_funding")
        reasons.append(f"Funding منفی است ({_f(funding)*100:.3f}%)؛ نگهداری پوزیشن Short برای بخشی از بازار پرهزینه/شلوغ است")
    if short_share is not None and _f(short_share) >= 0.55:
        crowded = True; score += 20; evidence.append("short_account_share")
        reasons.append(f"سهم حساب‌های Short حدود {_f(short_share)*100:.1f}% گزارش شده؛ این نسبت تعداد حساب‌هاست، نه حجم دلاری پوزیشن‌ها")
    if oi_change is not None and _f(oi_change) >= 2:
        score += 5
        reasons.append(f"Open Interest حدود {_f(oi_change):+.1f}% بالا رفته؛ فقط افزایش موقعیت‌های باز را نشان می‌دهد و جهت Long/Short را مشخص نمی‌کند")
    active = False
    if price_change >= 0.5 and oi_change is not None and _f(oi_change) <= -1:
        active = True; score += 30; evidence.append("price_up_oi_down")
        reasons.append(f"قیمت در ۴ کندل {price_change:+.2f}% رشد کرده و OI {_f(oi_change):+.2f}% افت کرده؛ با بسته‌شدن Shortها سازگار است")
    if taker_ratio is not None and _f(taker_ratio) >= 1.2:
        score += 12; evidence.append("futures_taker_buy")
        reasons.append(f"در معاملات تهاجمی فیوچرز، خرید برتری دارد (نسبت Buy/Sell برابر {_f(taker_ratio):.2f})؛ به‌تنهایی اثبات اسکوییز نیست")
    buy_liq, sell_liq = _f(liq.get("buy_quote")), _f(liq.get("sell_quote"))
    if liq.get("available") and buy_liq >= 25000 and buy_liq > max(sell_liq*1.5, 0):
        active = True; score += 18; evidence.append("buy_side_liquidations")
        reasons.append("رویدادهای لیکوییدیشن سمت BUY بیشتر از SELL ثبت شده‌اند؛ می‌تواند نشانه بسته‌شدن اجباری Shortها باشد (داده ناقص است)")
    trigger = active or "futures_taker_buy" in evidence
    qualified = crowded and trigger and score >= 52
    if qualified:
        reasons.insert(0, "احتمال ازدحام پوزیشن‌های Short و فشار برای بسته‌شدن آن‌ها؛ نه تأیید قطعی Short Squeeze")
    return min(score, 90), reasons, {"qualified":qualified, "data_available":True, "evidence":evidence,
        "crowded_short":crowded, "active_squeeze_evidence":active, "price_change_4h_pct":price_change,
        "oi_change_pct":oi_change, "funding_rate":funding, "short_account":short_share,
        "taker_buy_sell_ratio":taker_ratio, "liquidations":liq}


def _demand_path(df):
    score, reasons = 0, []
    vol_ratio, buy_share = _volume_metrics(df)
    price_change = _pct(df.close, 4)
    if vol_ratio >= 1.8:
        score += 25; reasons.append(f"حجم معاملات کندل اخیر {vol_ratio:.1f} برابر میانه ۲۴ کندل قبل است")
    elif vol_ratio >= 1.4:
        score += 17; reasons.append(f"حجم معاملات افزایش یافته ({vol_ratio:.1f} برابر میانه قبلی)")
    if buy_share is not None and buy_share >= 0.62:
        score += 25; reasons.append(f"سهم خرید تهاجمی در بازار Spot برابر {buy_share*100:.1f}% است؛ خریداران در کندل اخیر دست بالا را دارند")
    elif buy_share is not None and buy_share >= 0.56:
        score += 15; reasons.append(f"خرید تهاجمی Spot کمی برتری دارد ({buy_share*100:.1f}%)")
    if price_change >= 0.4:
        score += 10; reasons.append(f"قیمت در ۴ کندل اخیر {price_change:+.2f}% رشد کرده است")
    qualified = vol_ratio >= 1.4 and buy_share is not None and buy_share >= 0.58 and price_change > 0
    return min(score, 60), reasons, {"qualified":qualified, "volume_ratio":vol_ratio, "spot_taker_buy_share":buy_share, "price_change_4h_pct":price_change}


def _prebreakout_path(df):
    score, reasons = 0, []
    close = _f(df.close.iloc[-1])
    resistance = _f(df.high.iloc[-21:-1].max()) if len(df) >= 22 else _f(df.high.iloc[:-1].max())
    distance = (resistance/close-1)*100 if close else None
    if distance is not None and 0 <= distance <= 1.8:
        score += 25; reasons.append(f"قیمت حدود {distance:.2f}% زیر مقاومت کوتاه‌مدت قرار دارد")
    atr = _atr(df)
    compressed = False
    if len(atr.dropna()) >= 25:
        cur = _f(atr.iloc[-1]/close*100) if close else 0
        hist = (atr/df.close*100).dropna().iloc[-25:-1]
        if len(hist) and cur < _f(hist.median())*.82:
            compressed = True; score += 20; reasons.append("نوسان نسبت به میانگین اخیر فشرده شده؛ احتمال حرکت بزرگ‌تر وجود دارد اما جهت آن قطعی نیست")
    ema20 = _f(df.close.ewm(span=20, adjust=False).mean().iloc[-1])
    above = close > ema20
    if above:
        score += 10; reasons.append("قیمت بالای EMA20 قرار دارد")
    qualified = distance is not None and 0 <= distance <= 1.8 and compressed and above
    return min(score,55), reasons, {"qualified":qualified, "distance_to_resistance_pct":distance, "volatility_compressed":compressed}


def _momentum_path(df):
    score, reasons = 0, []
    close = _f(df.close.iloc[-1])
    ema9 = _f(df.close.ewm(span=9, adjust=False).mean().iloc[-1])
    ema21 = _f(df.close.ewm(span=21, adjust=False).mean().iloc[-1])
    rsi = _f(_rsi(df.close).iloc[-1])
    change = _pct(df.close,4)
    trend = close > ema9 > ema21
    if trend:
        score += 25; reasons.append("چیدمان قیمت و میانگین‌ها صعودی است (قیمت بالای EMA9 و EMA9 بالای EMA21)")
    if change >= .8:
        score += 15; reasons.append(f"شتاب قیمت در ۴ کندل اخیر {change:+.2f}% است")
    if 50 <= rsi <= 70:
        score += 10; reasons.append(f"RSI برابر {rsi:.0f} است؛ مومنتوم مثبت و هنوز نه‌چندان داغ")
    elif rsi > 75:
        reasons.append(f"RSI برابر {rsi:.0f} است؛ خطر ورود دیرهنگام و داغ‌شدن حرکت وجود دارد")
    qualified = trend and 50 <= rsi <= 72 and .3 <= change <= 4.0
    return min(score,50), reasons, {"qualified":qualified, "rsi":rsi, "change_4_candles_pct":change}


def _positioning_read(futures, demand_details):
    out = {"label":"داده کافی برای تشخیص جهت غالب پوزیشن‌ها موجود نیست", "short_crowded":False, "buy_pressure":False, "evidence":[]}
    if futures:
        funding, short_share = futures.get("funding_rate"), futures.get("short_account")
        if funding is not None and _f(funding) <= -.0002:
            out["short_crowded"] = True; out["evidence"].append(f"Funding منفی ({_f(funding)*100:.3f}%)")
        if short_share is not None and _f(short_share) >= .55:
            out["short_crowded"] = True; out["evidence"].append(f"سهم حساب‌های Short برابر {_f(short_share)*100:.1f}%")
        if futures.get("taker_buy_sell_ratio") is not None and _f(futures["taker_buy_sell_ratio"]) >= 1.2:
            out["buy_pressure"] = True; out["evidence"].append(f"نسبت خرید/فروش تهاجمی فیوچرز {_f(futures['taker_buy_sell_ratio']):.2f}")
    share = demand_details.get("spot_taker_buy_share")
    if share is not None and share >= .60:
        out["buy_pressure"] = True; out["evidence"].append(f"سهم خرید تهاجمی Spot برابر {share*100:.1f}%")
    if out["short_crowded"] and out["buy_pressure"]:
        out["label"] = "ازدحام احتمالی Short همراه با فشار خرید"
    elif out["short_crowded"]:
        out["label"] = "نشانه‌های ازدحام احتمالی پوزیشن‌های Short؛ فشار خرید هنوز تأیید نشده"
    elif out["buy_pressure"]:
        out["label"] = "فشار خرید بیشتر از فروش دیده می‌شود؛ شواهد Short Crowding کافی نیست"
    return out


def analyze_coin(symbol, cg_id, df, ticker_info, btc_df=None, futures_data=None):
    if df is None or len(df) < 60:
        raise ValueError("At least 60 candles are required")
    ticker_info = ticker_info or {}
    price = _f(df.close.iloc[-1])
    if _f(ticker_info.get("price")) <= 0:
        ticker_info["price"] = price
    regime = _market_regime(btc_df)
    fut = futures_data or {}
    paths = {
        "short_squeeze":_short_squeeze_path(df,fut),
        "demand_volume":_demand_path(df),
        "pre_breakout":_prebreakout_path(df),
        "momentum":_momentum_path(df),
    }
    path_scores = {k:v[0] for k,v in paths.items()}
    qualified = [k for k,v in paths.items() if v[2].get("qualified")]
    reasons=[]
    for key in qualified:
        reasons.extend(paths[key][1])
    demand_details = paths["demand_volume"][2]
    positioning = _positioning_read(fut,demand_details)
    if regime.get("reason"):
        reasons.append(regime["reason"])
    bid, ask = _f(ticker_info.get("bid")), _f(ticker_info.get("ask"))
    spread = (ask-bid)/((ask+bid)/2)*100 if bid>0 and ask>bid else None
    sorted_scores=sorted(path_scores.values(),reverse=True)
    score=max(0,min(100,round(sorted_scores[0]+(sorted_scores[1]*.25 if len(sorted_scores)>1 else 0)-regime["risk_penalty"])))
    atr_value=_f(_atr(df).iloc[-1])
    atr_pct=atr_value/price*100 if price else 0
    # Build conservative, volatility-aware levels. The levels are estimates, not guarantees.
    recent_low=_f(df.low.iloc[-12:].min())
    stop=max(min(price-1.6*atr_value, recent_low-0.15*atr_value), price*.90)
    if stop>=price:
        stop=price-max(1.8*atr_value,price*.025)
    risk=price-stop
    entry_low=price*.998
    entry_high=price*1.002
    entry_mid=(entry_low+entry_high)/2
    tp1,tp2,tp3=entry_mid+risk*2,entry_mid+risk*3,entry_mid+risk*4
    change24=_f(ticker_info.get("change_24h"))
    change4=_pct(df.close,4)
    volume24=_f(ticker_info.get("volume_24h"))
    spread_ok=spread is None or spread<=.25
    liquidity_ok=volume24>=5_000_000 and spread_ok
    not_chasing=change24<=8 and change4<=4.0
    reward_risk=(tp1-entry_mid)/risk if risk>0 else 0
    # Confirmation gates: at least one independent path AND actual buyer/covering confirmation.
    demand_ok=demand_details.get("qualified",False)
    squeeze_details=paths["short_squeeze"][2]
    squeeze_ok=squeeze_details.get("qualified",False)
    momentum_ok=paths["momentum"][2].get("qualified",False)
    prebreakout_ok=paths["pre_breakout"][2].get("qualified",False)
    confirmation_ok=demand_ok or squeeze_ok or (momentum_ok and demand_details.get("spot_taker_buy_share") is not None and demand_details.get("spot_taker_buy_share")>=.55)
    setup_ok=bool(qualified) and (demand_ok or squeeze_ok or momentum_ok or prebreakout_ok)
    entry_confirmed=setup_ok and confirmation_ok and liquidity_ok and not_chasing and reward_risk>=1.8 and stop<price
    # Only emit reasons tied to measured evidence; keep all path detail for audit.
    return {
        "symbol":symbol,"cg_id":cg_id,"price":price,"change_24h":change24,
        "change_7d":_pct(df.close,min(168,len(df)-1)),"volume_24h":volume24,
        "trades_24h":int(ticker_info.get("trades_24h",0) or 0),"spread_pct":spread,
        "score":score,"path_scores":path_scores,"qualified_paths":qualified,
        "path_details":{k:v[2] for k,v in paths.items()},"futures":fut,
        "market_regime":regime,"market_positioning":positioning,"reasons":list(dict.fromkeys(reasons)),
        "entry_low":round(entry_low,10),"entry_high":round(entry_high,10),"stop":round(stop,10),
        "tp1":round(tp1,10),"tp2":round(tp2,10),"tp3":round(tp3,10),
        "atr_pct":atr_pct,"reward_risk":round(reward_risk,2),
        "entry_confirmed":entry_confirmed,"entry_checks":{
            "setup_ok":setup_ok,"buyer_or_covering_confirmation":confirmation_ok,
            "liquidity_ok":liquidity_ok,"not_chasing":not_chasing,"risk_reward_ok":reward_risk>=1.8,
            "demand_confirmed":demand_ok,"squeeze_confirmed":squeeze_ok,
            "momentum_confirmed":momentum_ok,"prebreakout_confirmed":prebreakout_ok},
        "timestamp":datetime.now(timezone.utc).isoformat(),
        "signal_type":"SHORT_SQUEEZE" if squeeze_ok else ("DEMAND_VOLUME" if demand_ok else (qualified[0].upper() if qualified else "WATCH"))
    }


def passes_filters(coin):
    """Strict Spot-buy gate. A high score alone can never create a signal."""
    if not coin.get("entry_confirmed"):
        return False
    if coin.get("volume_24h",0)<5_000_000:
        return False
    if coin.get("spread_pct") is not None and coin["spread_pct"]>.25:
        return False
    if coin.get("change_24h",0)>8:
        return False
    if coin.get("reward_risk",0)<1.8:
        return False
    if not coin.get("reasons"):
        return False
    return True


def get_signal_tier(score):
    return "A" if score>=80 else "B" if score>=72 else "WATCH"


if __name__ == "__main__":
    print("ViaChart evidence-based Spot strategy loaded")
