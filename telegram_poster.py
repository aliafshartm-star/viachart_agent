"""Clear Persian Telegram posts. Only confirmed Spot-buy signals are published."""
import html, logging, os
from telegram import Bot, InputFile
from telegram.constants import ParseMode

log=logging.getLogger(__name__)
CHANNEL_ID=os.environ.get("TELEGRAM_CHANNEL_ID","@binancesignal_ai")
CHANNEL_HANDLE="@viachart_app"


def _fmt(value):
    try: p=float(value or 0)
    except (TypeError,ValueError): return "—"
    if p>=1000: return f"${p:,.2f}"
    if p>=1: return f"${p:,.4f}"
    if p>=.01: return f"${p:.5f}"
    return f"${p:.8f}"


def _safe(text): return html.escape(str(text),quote=False)


def _strategy_names(paths):
    names={"short_squeeze":"احتمال Short Squeeze", "demand_volume":"افزایش تقاضا و فشار خرید Spot",
           "pre_breakout":"آمادگی پیش از شکست مقاومت", "momentum":"مومنتوم صعودی"}
    return " + ".join(names.get(p,p) for p in paths) if paths else "—"


def build_signal_post(a):
    base=a.get("symbol","").replace("USDT","")
    paths=a.get("qualified_paths",[])
    positioning=a.get("market_positioning",{}) or {}
    checks=a.get("entry_checks",{}) or {}
    lines=[
        "🟢 <b>ViaChart | سیگنال خرید Spot تأییدشده</b>",
        f"<b>{_safe(base)}/USDT</b> | امتیاز کیفیت: <b>{int(a.get('score',0))}/100</b>",
        f"💵 قیمت بررسی: <b>{_fmt(a.get('price'))}</b>",
        "",
        "<b>🧠 تحلیل بازار به زبان ساده</b>",
        f"• نوع فرصت: {_safe(_strategy_names(paths))}",
        f"• وضعیت فشار بازار: {_safe(positioning.get('label','اطلاعات کافی نیست'))}",
    ]
    evidence=positioning.get("evidence") or []
    for item in evidence[:4]: lines.append(f"  - {_safe(item)}")
    lines += ["", "<b>🔎 چرا این خرید تأیید شد؟</b>"]
    reasons=a.get("reasons") or []
    if reasons:
        lines.extend(f"• {_safe(r)}" for r in reasons[:8])
    else:
        lines.append("• شواهد توضیحی کافی در خروجی تحلیل ثبت نشده؛ این مورد باید بررسی شود.")
    lines += [
        "", "<b>📍 برنامه معامله</b>",
        f"• محدوده ورود: <b>{_fmt(a.get('entry_low'))} تا {_fmt(a.get('entry_high'))}</b>",
        f"• حد ضرر: <b>{_fmt(a.get('stop'))}</b>",
        f"• هدف ۱: <b>{_fmt(a.get('tp1'))}</b>",
        f"• هدف ۲: <b>{_fmt(a.get('tp2'))}</b>",
        f"• هدف ۳: <b>{_fmt(a.get('tp3'))}</b>",
        f"• نسبت سود به ریسک تا هدف اول: <b>{_safe(a.get('reward_risk','—'))}:1</b>",
    ]
    if "short_squeeze" in paths:
        lines += ["", "⚠️ <b>توضیح Short Squeeze:</b> داده‌ها با ازدحام Short و فشار برای بسته‌شدن آن‌ها سازگارند؛ این تشخیص احتمالی است، نه قطعیت."]
    if not checks.get("buyer_or_covering_confirmation",False):
        lines += ["", "⚠️ تأیید خریدار/پوشش Short در داده‌های فعلی ثبت نشده است؛ ارسال این سیگنال باید متوقف و بررسی شود."]
    lines += ["", "⚠️ این تحلیل تضمین سود نیست؛ حد ضرر و مدیریت سرمایه ضروری است.", f"📢 {CHANNEL_HANDLE}", f"#ViaChart #{_safe(base)} #Spot"]
    return "\n".join(lines)


async def send_post(text,chart_path=None,disable_notification=False):
    token=os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        log.error("TELEGRAM_BOT_TOKEN is not configured"); return False
    bot=Bot(token=token)
    try:
        if chart_path and os.path.exists(chart_path) and len(text)<=1024:
            with open(chart_path,"rb") as f:
                await bot.send_photo(chat_id=CHANNEL_ID,photo=InputFile(f),caption=text,parse_mode=ParseMode.HTML,disable_notification=disable_notification)
        else:
            await bot.send_message(chat_id=CHANNEL_ID,text=text[:4096],parse_mode=ParseMode.HTML,disable_notification=disable_notification)
        return True
    except Exception as exc:
        log.exception("Telegram delivery failed: %s",exc); return False


async def post_signal(analysis_data,chart_path=None):
    # Safety gate at the publishing boundary: never publish a mere watch/early setup.
    if not analysis_data.get("entry_confirmed"):
        log.warning("Refusing to publish unconfirmed setup for %s",analysis_data.get("symbol")); return False
    return await send_post(build_signal_post(analysis_data),chart_path)


async def post_early_alert(_analysis_data):
    """Legacy compatibility only. ViaChart no longer publishes early alerts."""
    log.info("Early alerts are disabled by strategy policy")
    return False
