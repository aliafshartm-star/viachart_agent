"""Duplicate-signal guard for Spot entries and early alerts."""
from datetime import datetime, timezone


def _hours_since(date_str):
    if not date_str:
        return 10**9
    try:
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, (datetime.now(timezone.utc) - dt).total_seconds() / 3600)
    except Exception:
        return 10**9


def should_send(symbol, current_analysis, history, kind="SPOT_ENTRY"):
    """Do not duplicate an open entry; alerts have a shorter independent cooldown."""
    now_price = current_analysis.get("price", 0)
    if kind == "EARLY_ALERT":
        previous = [r for r in history if r.get("kind") == "EARLY_ALERT"]
        if previous and _hours_since(previous[-1].get("date")) < 24:
            return {"decision": "SKIP", "reason": "برای این ارز در ۲۴ ساعت اخیر هشدار اولیه ارسال شده است"}
        return {"decision": "SEND", "reason": "هشدار اولیه جدید"}

    entries = [r for r in history if r.get("kind", "SPOT_ENTRY") == "SPOT_ENTRY"]
    if not entries:
        return {"decision": "SEND", "reason": f"اولین سیگنال اسپات {symbol}"}
    last = entries[-1]
    result = last.get("result", "OPEN") or "OPEN"
    if "OPEN" in result:
        old_price = last.get("price_at_signal", 0) or 0
        change = (now_price / old_price - 1) * 100 if old_price else 0
        return {"decision": "SKIP", "reason": f"سیگنال قبلی هنوز باز است ({change:+.1f}%)"}
    hours = _hours_since(last.get("date"))
    if hours < 168:
        return {"decision": "SKIP", "reason": f"پس از سیگنال قبلی باید حداقل ۷ روز فاصله باشد ({hours:.0f} ساعت)"}
    return {"decision": "SEND", "reason": "سیگنال قبلی بسته شده و دوره انتظار تمام شده است"}
