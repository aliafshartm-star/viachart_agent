"""ViaChart v4: multi-path, high-selectivity Spot opportunity engine.

Futures metrics are contextual evidence only; signals are always Spot long ideas.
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


def _safe_float(value, default=0.0):
    try:
        return float(value) if value is not None and np.isfinite(float(value)) else default
    except (TypeError, ValueError):
        return default


def _pct_change(series, periods):
    if len(series) <= periods or _safe_float(series.iloc[-periods-1]) == 0:
        return 0.0
    return (float(series.iloc[-1]) / float(series.iloc[-periods-1]) - 1) * 100


def _rsi(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def _atr(df, period=14):
    prev = df["close"].shift(1)
    tr = pd.concat([(df["high"] - df["low"]), (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def _volume_metrics(df):
    quote = df["quote_volume"] if "quote_volume" in df else df["volume"] * df["close"]
    baseline = quote.iloc[-25:-1].median() if len(quote) >= 25 else quote.iloc[:-1].median()
    current = _safe_float(quote.iloc[-1])
    ratio = current / baseline if _safe_float(baseline) > 0 else 0
    taker_ratio = None
    if "taker_buy_quote" in df and current > 0:
        taker_ratio = _safe_float(df["taker_buy_quote"].iloc[-1]) / current
    return ratio, taker_ratio


def _market_regime(btc_df):
    if btc_df is None or len(btc_df) < 30:
        return {"state": "UNKNOWN", "risk_penalty": 0, "reason": "داده کافی BTC در دسترس نیست"}
    change_24h = _pct_change(btc_df["close"], 24)
    ema20 = btc_df["close"].ewm(span=20, adjust=False).mean().iloc[-1]
    price = float(btc_df["close"].iloc[-1])
    if change_24h <= -3 and price < ema20:
        return {"state": "RISK_OFF", "risk_penalty": 12, "reason": f"ضعف بازار BTC ({change_24h:.1f}% در ۲۴ ساعت)"}
    if change_24h < -1.5:
        return {"state": "CAUTIOUS", "risk_penalty": 6, "reason": f"بازار محتاط؛ BTC {change_24h:.1f}%"}
    return {"state": "NORMAL", "risk_penalty": 0, "reason": f"وضعیت BTC: {change_24h:+.1f}%"}


def _short_squeeze_path(df, futures):
    """Score a crowded-short setup separately from evidence of an active squeeze.

    OI rising alone is not bearish or bullish. A more convincing active-covering
    pattern is price rising while OI falls, ideally with buy-side liquidations.
    """
    score, reasons, evidence = 0, [], []
    if not futures or not futures.get("available"):
        return score, reasons, {"qualified": False, "data_available": False,
                                "active_squeeze_evidence": False}

    oi_change = futures.get("oi_change_pct")
    funding = futures.get("funding_rate")
    short_share = futures.get("short_account")
    taker_ratio = futures.get("taker_buy_sell_ratio")
    liquidation = futures.get("liquidations") or {}
    price_change = _pct_change(df["close"], 4)

    crowded_short = False
    if funding is not None and funding <= -0.0002:
        score += 25; crowded_short = True; evidence.append("negative_funding")
        reasons.append(f"Funding به‌طور معنادار منفی است ({funding * 100:.3f}%)")
    if short_share is not None and short_share >= 0.55:
        score += 25; crowded_short = True; evidence.append("short_account_crowding")
        reasons.append(f"سهم حساب‌های Short نسبتاً بالا است ({short_share * 100:.1f}%)")

    # OI growth is only evidence that positions are building, not that they are shorts.
    if oi_change is not None and oi_change >= 2:
        score += 5
        reasons.append(f"Open Interest افزایش یافته ({oi_change:+.1f}%)؛ جهت پوزیشن‌ها نامشخص است")

    active_covering = False
    if price_change >= 0.5 and oi_change is not None and oi_change <= -1.0:
        score += 30; active_covering = True; evidence.append("price_up_oi_down")
        reasons.append(f"قیمت رشد کرده ولی OI کاهش یافته ({price_change:+.2f}% قیمت / {oi_change:+.2f}% OI)؛ سازگار با بستن پوزیشن‌ها")
    if taker_ratio is not None and taker_ratio >= 1.20:
        score += 15; evidence.append("taker_buy_pressure")
        reasons.append(f"خرید تهاجمی در فیوچرز برتری دارد (نسبت {taker_ratio:.2f})")
    liq_buy = _safe_float(liquidation.get("buy_quote"))
    liq_sell = _safe_float(liquidation.get("sell_quote"))
    if liquidation.get("available") and liq_buy >= 25_000 and liq_buy > max(liq_sell * 1.5, 0):
        score += 20; active_covering = True; evidence.append("buy_side_liquidations")
        reasons.append("لیکوییدیشن‌های سمت BUY ثبت شده‌اند؛ می‌توانند با بسته‌شدن اجباری شورت‌ها سازگار باشند")

    # Require both a crowded-short backdrop and at least one trigger/confirmation.
    # This avoids calling simple OI expansion a squeeze.
    trigger = active_covering or "taker_buy_pressure" in evidence
    qualified = crowded_short and trigger and score >= 55
    if qualified:
        label = "نشانه‌های فعال احتمالی Short Squeeze" if active_covering else "احتمال آماده‌شدن شرایط Short Squeeze"
        reasons.insert(0, label)
    return min(score, 90), reasons, {
        "qualified": qualified, "data_available": True, "evidence": evidence,
        "crowded_short": crowded_short, "active_squeeze_evidence": active_covering,
        "price_change_4h_pct": price_change, "oi_change_pct": oi_change,
        "funding_rate": funding, "short_account": short_share,
        "taker_buy_sell_ratio": taker_ratio, "liquidations": liquidation,
    }

def _demand_volume_path(df):
    score, reasons = 0, []
    vol_ratio, taker_ratio = _volume_metrics(df)
    if vol_ratio >= 2.0:
        score += 30; reasons.append(f"حجم معاملات {vol_ratio:.1f} برابر میانه ۲۴ کندل قبلی")
    elif vol_ratio >= 1.5:
        score += 20; reasons.append(f"افزایش حجم معاملات ({vol_ratio:.1f}x)")
    elif vol_ratio >= 1.25:
        score += 10; reasons.append(f"رشد نسبی حجم ({vol_ratio:.1f}x)")
    if taker_ratio is not None:
        if taker_ratio >= 0.62:
            score += 25; reasons.append(f"سهم خرید تهاجمی اسپات {taker_ratio * 100:.1f}%")
        elif taker_ratio >= 0.55:
            score += 15; reasons.append(f"برتری نسبی خریداران ({taker_ratio * 100:.1f}%)")
    return min(score, 55), reasons, {"volume_ratio": vol_ratio, "spot_taker_buy_share": taker_ratio}


def _prebreakout_path(df):
    score, reasons = 0, []
    close = float(df["close"].iloc[-1])
    prior_high = float(df["high"].iloc[-21:-1].max()) if len(df) >= 22 else float(df["high"].iloc[:-1].max())
    if prior_high > 0:
        distance = (prior_high / close - 1) * 100
        if 0 <= distance <= 2.5:
            score += 25; reasons.append(f"قیمت {distance:.1f}% با مقاومت کوتاه‌مدت فاصله دارد")
    atr = _atr(df)
    if len(atr.dropna()) >= 25:
        current_atr_pct = float(atr.iloc[-1] / close * 100)
        historical = (atr / df["close"] * 100).dropna().iloc[-25:-1]
        if len(historical) and current_atr_pct < float(historical.median()) * 0.8:
            score += 20; reasons.append("فشردگی نوسان پیش از حرکت احتمالی")
    ema20 = df["close"].ewm(span=20, adjust=False).mean().iloc[-1]
    if close >= ema20:
        score += 10; reasons.append("قیمت بالای EMA20 قرار دارد")
    return min(score, 55), reasons, {"distance_to_resistance_pct": ((prior_high / close - 1) * 100 if close else None)}


def _momentum_path(df):
    score, reasons = 0, []
    close = float(df["close"].iloc[-1])
    ema9 = df["close"].ewm(span=9, adjust=False).mean().iloc[-1]
    ema21 = df["close"].ewm(span=21, adjust=False).mean().iloc[-1]
    rsi = float(_rsi(df["close"]).iloc[-1])
    change_4 = _pct_change(df["close"], 4)
    if close > ema9 > ema21:
        score += 25; reasons.append("ساختار مومنتوم صعودی (قیمت > EMA9 > EMA21)")
    if change_4 >= 1:
        score += 15; reasons.append(f"شتاب قیمت در ۴ کندل اخیر ({change_4:+.1f}%)")
    if 48 <= rsi <= 72:
        score += 10; reasons.append(f"RSI در محدوده مومنتوم سالم ({rsi:.0f})")
    elif rsi > 78:
        reasons.append(f"هشدار داغ‌شدن مومنتوم (RSI {rsi:.0f})")
    return min(score, 50), reasons, {"rsi": rsi, "change_4_candles_pct": change_4}


def analyze_coin(symbol, cg_id, df, ticker_info, btc_df=None, futures_data=None):
    if df is None or len(df) < 60:
        raise ValueError("At least 60 candles are required")
    ticker_info = ticker_info or {}
    if _safe_float(ticker_info.get("price")) <= 0:
        ticker_info["price"] = float(df["close"].iloc[-1])

    regime = _market_regime(btc_df)
    paths = {}
    paths["short_squeeze"] = _short_squeeze_path(df, futures_data or {})
    paths["demand_volume"] = _demand_volume_path(df)
    paths["pre_breakout"] = _prebreakout_path(df)
    paths["momentum"] = _momentum_path(df)

    path_scores = {name: value[0] for name, value in paths.items()}
    qualified_paths = [name for name, value in paths.items() if value[2].get("qualified")]
    # Other independent paths qualify on their own evidence threshold.
    if path_scores["demand_volume"] >= 30: qualified_paths.append("demand_volume")
    if path_scores["pre_breakout"] >= 35: qualified_paths.append("pre_breakout")
    if path_scores["momentum"] >= 35: qualified_paths.append("momentum")

    reasons = []
    for name in qualified_paths:
        reasons.extend(paths[name][1])
    if regime["reason"]:
        reasons.append(regime["reason"])

    volume_24h = _safe_float(ticker_info.get("volume_24h"))
    spread_pct = None
    bid, ask = _safe_float(ticker_info.get("bid")), _safe_float(ticker_info.get("ask"))
    if bid > 0 and ask > bid:
        spread_pct = (ask - bid) / ((ask + bid) / 2) * 100

    # Quality score: best independent path plus corroboration, not a forced signal quota.
    sorted_scores = sorted(path_scores.values(), reverse=True)
    raw_score = sorted_scores[0] + (sorted_scores[1] * 0.25 if len(sorted_scores) > 1 else 0)
    score = max(0, min(100, round(raw_score - regime["risk_penalty"])))

    price = float(df["close"].iloc[-1])
    atr_value = _safe_float(_atr(df).iloc[-1])
    atr_pct = (atr_value / price * 100) if price > 0 else 0
    # ATR-based provisional levels; these must be validated in backtests before live use.
    stop_distance = max(1.8 * atr_value, price * 0.025)
    entry_low, entry_high = price * 0.997, price * 1.003
    stop = max(price - stop_distance, price * 0.90)
    risk = price - stop
    tp1, tp2, tp3 = price + risk * 2, price + risk * 3, price + risk * 4

    return {
        "symbol": symbol, "cg_id": cg_id, "price": price,
        "change_24h": _safe_float(ticker_info.get("change_24h")),
        "change_7d": _pct_change(df["close"], min(168, len(df)-1)),
        "volume_24h": volume_24h, "trades_24h": int(ticker_info.get("trades_24h", 0) or 0),
        "spread_pct": spread_pct, "score": score, "path_scores": path_scores,
        "qualified_paths": list(dict.fromkeys(qualified_paths)),
        "path_details": {name: value[2] for name, value in paths.items()},
        "futures": futures_data or {}, "market_regime": regime,
        "reasons": reasons, "entry_low": round(entry_low, 10),
        "entry_high": round(entry_high, 10), "stop": round(stop, 10),
        "tp1": round(tp1, 10), "tp2": round(tp2, 10), "tp3": round(tp3, 10),
        "atr_pct": atr_pct, "timestamp": datetime.now(timezone.utc).isoformat(),
        "signal_type": "SHORT_SQUEEZE" if "short_squeeze" in qualified_paths else (qualified_paths[0].upper() if qualified_paths else "WATCH"),
    }


def passes_filters(coin):
    """Hard safety filters plus independent setup qualification."""
    if coin.get("volume_24h", 0) < 5_000_000:
        return False
    if coin.get("spread_pct") is not None and coin["spread_pct"] > 0.35:
        return False
    if coin.get("price", 0) <= 0 or coin.get("stop", 0) <= 0:
        return False
    if not coin.get("qualified_paths"):
        return False
    # Avoid chasing already extended daily moves.
    if coin.get("change_24h", 0) > 12:
        return False
    entry_mid = (coin["entry_low"] + coin["entry_high"]) / 2
    risk = entry_mid - coin["stop"]
    reward = coin["tp1"] - entry_mid
    if risk <= 0 or reward / risk < 1.8:
        return False
    return True


def get_signal_tier(score):
    if score >= 75: return "A"
    if score >= 65: return "B"
    return "WATCH"


if __name__ == "__main__":
    print("ViaChart v4 strategy module loaded")
