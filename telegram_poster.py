"""Telegram rendering and delivery for ViaChart alerts and Spot entries."""
import logging
import os

from telegram import Bot, InputFile
from telegram.constants import ParseMode

log = logging.getLogger(__name__)
CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID", "@binancesignal_ai")
CHANNEL_HANDLE = "@viachart_app"


def _fmt(value):
    p = float(value or 0)
    if p >= 1000: return f"${p:,.2f}"
    if p >= 1: return f"${p:,.4f}"
    if p >= 0.01: return f"${p:.5f}"
    return f"${p:.8f}"


def _pct(a, b):
    return f"{((b / a - 1) * 100):+.1f}%" if a else "—"


def _strategy_label(a):
    paths = a.get("qualified_paths", [])
    labels = {
        "short_squeeze": "احتمال Short Squeeze",
        "demand_volume": "ورود تقاضا و افزایش حجم",
        "pre_breakout": "آمادگی پیش از شکست مقاومت",
        "momentum": "مومنتوم صعودی",
    }
    return "، ".join(labels.get(p, p) for p in paths) or "در حال بررسی"


def build_signal_post(a):
    symbol = a["symbol"].replace("USDT", "")
    lines = [
        f"🟢 <b>ViaChart | SPOT ENTRY</b>",
        f"<b>{symbol}/USDT</b>  | امتیاز کیفیت: <b>{a['score']}/100</b>",
        f"💵 قیمت بررسی: {_fmt(a['price'])}",
        f"🎯 محدوده ورود: {_fmt(a['entry_low'])} تا {_fmt(a['entry_high'])}",
        f"🛑 حد ضرر: {_fmt(a['stop'])}",
        f"✅ اهداف: {_fmt(a['tp1'])} / {_fmt(a['tp2'])} / {_fmt(a['tp3'])}",
        f"📐 بازده هدف اول نسبت به ورود: {_pct(a['entry_high'], a['tp1'])}",
        f"🧭 نوع فرصت: {_strategy_label(a)}",
        "", "<b>دلایل تحلیل:</b>",
    ]
    lines.extend(f"• {reason}" for reason in a.get("reasons", [])[:8])
    futures = a.get("futures", {})
    if "short_squeeze" in a.get("qualified_paths", []):
        lines += ["", "<b>شواهد فیوچرز:</b>"]
        if futures.get("funding_rate") is not None:
            lines.append(f"• Funding: {futures['funding_rate'] * 100:.4f}%")
        if futures.get("oi_change_pct") is not None:
            lines.append(f"• تغییر OI: {futures['oi_change_pct']:+.2f}%")
        if futures.get("short_account") is not None:
            lines.append(f"• سهم حساب‌های Short: {futures['short_account'] * 100:.1f}%")
        if futures.get("taker_buy_sell_ratio") is not None:
            lines.append(f"• نسبت Taker Buy/Sell: {futures['taker_buy_sell_ratio']:.2f}")
        liquidation = futures.get("liquidations") or {}
        if liquidation.get("available") and liquidation.get("events", 0):
            lines.append(f"• رویدادهای لیکوییدیشن ثبت‌شده در ساعت اخیر: {liquidation['events']}")
            lines.append(f"• لیکوییدیشن سمت BUY: {_fmt(liquidation.get('buy_quote', 0))} | سمت SELL: {_fmt(liquidation.get('sell_quote', 0))}")
    lines += ["", "⚠️ تحلیل کمکی؛ سود تضمین‌شده نیست. مدیریت ریسک ضروری است.", f"📢 {CHANNEL_HANDLE}", f"#ViaChart #{symbol} #Spot"]
    return "\n".join(lines)


def build_early_alert(a):
    symbol = a["symbol"].replace("USDT", "")
    lines = [
        f"🟡 <b>ViaChart | EARLY ALERT</b>",
        f"<b>{symbol}/USDT</b> | امتیاز: <b>{a['score']}/100</b>",
        f"💵 قیمت فعلی: {_fmt(a['price'])}",
        f"🧭 نوع فرصت: {_strategy_label(a)}", "",
        "<b>دلایل هشدار:</b>",
    ]
    lines.extend(f"• {reason}" for reason in a.get("reasons", [])[:6])
    lines += ["", "⏳ این هشدار، سیگنال خرید نیست؛ منتظر تأیید نقطه ورود بمانید.", f"📢 {CHANNEL_HANDLE}", f"#ViaChart #{symbol} #EarlyAlert"]
    return "\n".join(lines)


async def send_post(text, chart_path=None, disable_notification=False):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        log.error("TELEGRAM_BOT_TOKEN is not configured")
        return False
    bot = Bot(token=token)
    try:
        if chart_path and os.path.exists(chart_path) and len(text) <= 1024:
            with open(chart_path, "rb") as f:
                await bot.send_photo(chat_id=CHANNEL_ID, photo=InputFile(f), caption=text,
                                     parse_mode=ParseMode.HTML, disable_notification=disable_notification)
        else:
            await bot.send_message(chat_id=CHANNEL_ID, text=text[:4096], parse_mode=ParseMode.HTML,
                                   disable_notification=disable_notification)
        return True
    except Exception as exc:
        log.exception("Telegram delivery failed: %s", exc)
        return False


async def post_signal(analysis_data, chart_path=None):
    return await send_post(build_signal_post(analysis_data), chart_path)


async def post_early_alert(analysis_data):
    return await send_post(build_early_alert(analysis_data), disable_notification=True)
