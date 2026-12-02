"""Duplicate-signal guard for confirmed Spot entries."""
from datetime import datetime, timezone


def _hours_since(date_str):
    if not date_str: return 10**9
    try:
        dt=datetime.fromisoformat(date_str.replace("Z","+00:00"))
        if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
        return max(0,(datetime.now(timezone.utc)-dt).total_seconds()/3600)
    except Exception: return 10**9


def should_send(symbol,current_analysis,history,kind="SPOT_ENTRY"):
    """Only confirmed entries can pass; prevent duplicate open trades and rapid re-entry."""
    if kind!="SPOT_ENTRY":
        return {"decision":"SKIP","reason":"هشدارهای اولیه در تلگرام غیرفعال هستند"}
    if not current_analysis.get("entry_confirmed"):
        return {"decision":"SKIP","reason":"شرایط خرید هنوز تأیید نشده است"}
    entries=[r for r in history if r.get("kind","SPOT_ENTRY")=="SPOT_ENTRY"]
    if not entries:
        return {"decision":"SEND","reason":f"اولین سیگنال تأییدشده {symbol}"}
    last=entries[-1]
    result=last.get("result","OPEN") or "OPEN"
    if "OPEN" in result:
        old=last.get("price_at_signal",0) or 0
        now=current_analysis.get("price",0) or 0
        change=(now/old-1)*100 if old else 0
        return {"decision":"SKIP","reason":f"معامله قبلی هنوز باز است ({change:+.1f}%)"}
    hours=_hours_since(last.get("date"))
    if hours<72:
        return {"decision":"SKIP","reason":f"برای جلوگیری از سیگنال تکراری، {72-hours:.0f} ساعت دیگر صبر شود"}
    return {"decision":"SEND","reason":"معامله قبلی بسته شده و فاصله زمانی رعایت شده است"}
