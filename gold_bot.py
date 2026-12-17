import datetime
import logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s [ZAQORA] %(message)s')
import socket
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_only(*args, **kwargs):
    res = _orig_getaddrinfo(*args, **kwargs)
    return [r for r in res if r[0] == socket.AF_INET] or res
socket.getaddrinfo = _ipv4_only
from signal_tracker import record_signal
from ai_validator import verify_signal_with_gemini
from telegram import ReplyKeyboardMarkup
import os
import json
import time
import random
import asyncio
import urllib.parse
import urllib.request
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
from pro_analyzer import MegaMarketAnalyzer
from gold_ultra_engine import GoldUltraEngine
from news_filter import check_gold_news_status, build_full_news_digest, get_zaqora_exclusive_calendar, get_breaking_gold_news

_BG_TASKS = set()

def bg(fn, *args):
    # تشغيل دالة ثقيلة بالخلفية دون تأخير إرسال الإشارة، مع الاحتفاظ بمرجع المهمة
    import asyncio as _aio, logging as _lg
    t = _aio.create_task(_aio.to_thread(fn, *args))
    _BG_TASKS.add(t)
    def _done(x):
        _BG_TASKS.discard(x)
        if not x.cancelled() and x.exception():
            _lg.error("background task failed: %s", x.exception())
    t.add_done_callback(_done)

def load_env(path):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ[k.strip()] = v.strip().strip('"').strip("'")

load_env(os.path.expanduser("~/gold_bot/.gold_env"))
BOT_TOKEN = os.environ.get("GOLD_BOT_TOKEN", "")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "8620376561"))
TD_KEY = os.environ.get("TD_API_KEY", "")

STICKERS_PATH = os.path.expanduser("~/gold_bot/stickers.json")
STICKERS = {}
if os.path.exists(STICKERS_PATH):
    with open(STICKERS_PATH, "r", encoding="utf-8") as f:
        STICKERS = json.load(f)

def pick_sticker(sig: str):
    sig_u = sig.upper()
    for k, v in STICKERS.items():
        if sig_u in k.upper():
            if isinstance(v, str):
                return v
            if isinstance(v, list) and v:
                c = random.choice(v)
                return c.get("sticker") or c.get("file_id") if isinstance(c, dict) else c
            if isinstance(v, dict):
                return v.get("sticker") or v.get("file_id") or v.get("id")
    return None

_CACHE = {}
_HTF_CACHE = {}
SUBS_PATH = os.path.expanduser("~/gold_bot/subscribers.json")
def load_subs() -> set:
    try:
        return set(json.load(open(SUBS_PATH, encoding="utf-8"))) if os.path.exists(SUBS_PATH) else set()
    except Exception:
        return set()
def save_subs(s: set) -> None:
    try:
        json.dump(list(s), open(SUBS_PATH, "w", encoding="utf-8"))
    except Exception:
        pass
SUBSCRIBERS = load_subs()
LAST_NEWS_ALERT = {"key": "", "morning_day": ""}

LAST_ALERT_SIG = {"sig": "WAIT", "ts": 0.0}

TF_CONFIG = {
    "1m":    ("1min", "🕯️ 1m", "4h", 15),
    "5m":    ("5min", "🕯️ 5m", "4h", 30),
    "15m":   ("15min", "🕯️ 15m", "4h", 45),
    "30m":   ("30min", "🕯️ 30m", "4h", 60),
    "1h":    ("1h", "🕯️ 1H", "1day", 120),
    "4h":    ("4h", "🕯️ 4H", "1day", 300),
    "1d":    ("1day", "📅 1D", "1week", 600),
    "1w":    ("1week", "📆 1W", "1month", 1800),
    "1M":    ("1month", "🗓️ 1M", "1month", 3600),
}

def fetch_gold_candles(interval: str, outputsize: int = 70) -> list[dict]:
    api_base = "https://api." + "twelvedata.com" + "/time_series?"
    params = urllib.parse.urlencode({
        "symbol": "XAU/USD",
        "interval": interval,
        "outputsize": outputsize,
        "apikey": TD_KEY,
        "timezone": "Asia/Baghdad",
    })
    url = api_base + params
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "values" not in data or len(data["values"]) < 10:
        return []
    return list(reversed(data["values"]))

def get_htf_gold(htf_interval: str, now: float) -> list[dict]:
    if not htf_interval:
        return []
    if htf_interval in _HTF_CACHE and (now - _HTF_CACHE[htf_interval]["ts"]) < 1800:
        return _HTF_CACHE[htf_interval]["candles"]
    candles = fetch_gold_candles(htf_interval, 60)
    if candles:
        _HTF_CACHE[htf_interval] = {"ts": now, "candles": candles}
    return _HTF_CACHE.get(htf_interval, {}).get("candles", [])

def check_gold_psych_level(price: float) -> str:
    mod_10 = price % 10.0
    if mod_10 <= 1.2 or mod_10 >= 8.8:
        nearest = round(price / 10.0) * 10
        return f"⚠️ قرب مستوى نفسي قوي ({nearest:.2f})"
    mod_5 = price % 5.0
    if mod_5 <= 0.8 or mod_5 >= 4.2:
        nearest = round(price / 5.0) * 5
        return f"📍 قرب مستوى نفسي فرعي ({nearest:.2f})"
    return "✅ بعيد عن المستويات النفسية (مساحة حركة مفتوحة)"

def analyze_gold(mode: str) -> tuple[str, str]:
    mode = mode if mode == "1M" else mode.lower()
    now = time.monotonic()
    ttl = 45 if mode == "multi" else TF_CONFIG.get(mode, ("5min", "5m", "4h", 30))[3]
    if mode in _CACHE and (now - _CACHE[mode][0]) < ttl:
        return _CACHE[mode][1], _CACHE[mode][2]

    if mode == "multi":
        h4_candles = get_htf_gold("4h", now)
        d1_candles = get_htf_gold("1day", now)
        c_5m = fetch_gold_candles("5min", 70)
        c_15m = fetch_gold_candles("15min", 70)
        c_1h = fetch_gold_candles("1h", 70)
        if not c_5m or not c_15m or not c_1h:
            return "WAIT", "تعذر جلب بيانات الفريمات المتعددة للذهب حالياً."

        e5 = GoldUltraEngine(c_5m, h4_candles or c_5m).evaluate_gold()
        e15 = GoldUltraEngine(c_15m, h4_candles or c_15m).evaluate_gold()
        e1h = GoldUltraEngine(c_1h, d1_candles or h4_candles or c_1h).evaluate_gold()

        signals = [e5["signal"], e15["signal"], e1h["signal"]]
        price = float(c_5m[-1]["close"])
        psych = check_gold_psych_level(price)

        if signals.count("CALL") >= 2 and "PUT" not in signals:
            final_sig = "CALL"
        elif signals.count("PUT") >= 2 and "CALL" not in signals:
            final_sig = "PUT"
        else:
            final_sig = "WAIT"

        report = (
            f"🏆 **تقرير الذهب الشامل (XAU/USD)**\n"
            f"💰 السعر الحالي: `{price:.2f}`\n"
            f"{psych}\n\n"
            f"• فريم 5m: **{e5['signal']}** ({e5['confidence']}%)\n"
            f"• فريم 15m: **{e15['signal']}** ({e15['confidence']}%)\n"
            f"• فريم 1H: **{e1h['signal']}** ({e1h['confidence']}%)\n"
            f"• {e1h['notes'][1] if len(e1h['notes']) > 1 else ''}\n\n"
            f"🎯 القرار الموحد: **{final_sig}**"
        )
        _CACHE[mode] = (now, final_sig, report)
        return final_sig, report

    api_tf, label, htf_ref, _ = TF_CONFIG.get(mode, ("5min", "5m", "4h", 30))
    candles = fetch_gold_candles(api_tf, 70)
    if not candles:
        return "WAIT", f"تعذر جلب بيانات فريم {label} حالياً، حاول بعد لحظات."

    price = float(candles[-1]["close"])
    psych = check_gold_psych_level(price)

    if mode == "scalp":
        res = MegaMarketAnalyzer(candles, candles).generate_scalping_signal()
        sig, conf, reasons_list = res["signal"], res["confidence"], res["reasons"]
    else:
        htf_candles = get_htf_gold(htf_ref, now)
        eng = GoldUltraEngine(candles, htf_candles or candles).evaluate_gold()
        sig, conf, reasons_list = eng["signal"], eng["confidence"], eng["notes"]

    reasons_str = "\n".join(reasons_list[:5])
    report = (
        f"🥇 **تحليل الذهب XAU/USD ({label})**\n"
        f"💰 السعر الحالي: `{price:.2f}` | القوة: **{conf}%**\n"
        f"{psych}\n\n"
        f"{reasons_str}\n\n"
        f"📌 الإشارة: **{sig}**"
    )
    _CACHE[mode] = (now, sig, report)
    return sig, report

def main_menu(chat_id: int = 0):
    radar_on = chat_id in SUBSCRIBERS
    radar_label = "🔔 الرادار التلقائي: شغّال ✅" if radar_on else "🔕 الرادار التلقائي: متوقف (اضغط للتفعيل)"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("1m", callback_data="gold_1m"),
            InlineKeyboardButton("5m", callback_data="gold_5m"),
            InlineKeyboardButton("15m", callback_data="gold_15m"),
        ],
        [
            InlineKeyboardButton("30m", callback_data="gold_30m"),
            InlineKeyboardButton("1H", callback_data="gold_1h"),
            InlineKeyboardButton("4H", callback_data="gold_4h"),
        ],
        [
            InlineKeyboardButton("1D", callback_data="gold_1d"),
            InlineKeyboardButton("1W", callback_data="gold_1w"),
            InlineKeyboardButton("1M", callback_data="gold_1M"),
        ],
        [InlineKeyboardButton("📊 تقرير الذهب الشامل (Multi-TF)", callback_data="gold_multi")],
        [InlineKeyboardButton("📰 غرفة أخبار الذهب والبيانات (Live)", callback_data="gold_news")],
        [InlineKeyboardButton(radar_label, callback_data="toggle_radar")],
    ])

async def send_signal_with_sticker(bot, chat_id: int, sig: str, report: str):
    img_path = os.path.expanduser(f"~/gold_bot/images/{sig.lower()}.jpg")
    for _ in range(2):
        if os.path.exists(img_path):
            try:
                with open(img_path, "rb") as photo:
                    await bot.send_photo(chat_id=chat_id, photo=photo, reply_markup=gold_reply_keyboard(), read_timeout=30, write_timeout=30)
                return
            except Exception:
                await asyncio.sleep(1)

        st_id = pick_sticker(sig)
        if st_id:
            try:
                await bot.send_sticker(chat_id=chat_id, sticker=st_id, reply_markup=gold_reply_keyboard(), read_timeout=30, write_timeout=30)
                return
            except Exception:
                await asyncio.sleep(1)
    await bot.send_message(chat_id=chat_id, text=report, reply_markup=gold_reply_keyboard())

PENDING_MEDIA = {}

async def save_custom_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message and update.message.sticker:
        if ADMIN_ID and update.effective_chat.id != ADMIN_ID:
            return
        sid = update.message.sticker.file_id
        STICKERS["WAIT"] = sid
        with open(STICKERS_PATH, "w", encoding="utf-8") as f:
            json.dump(STICKERS, f, ensure_ascii=False, indent=2)
        await update.message.reply_text("✅ تم حفظ ملصق WAIT الشفاف بنجاح!", reply_markup=gold_reply_keyboard())
        return

    if update.message and update.message.text:
        cid = update.effective_chat.id
        t = update.message.text.strip()
        if t == "📰 أخبار أربيل":
            await update.message.reply_text("📰 جاري جلب أخبار الذهب بتوقيت أربيل...", reply_markup=gold_reply_keyboard())
            try:
                digest = await asyncio.to_thread(build_full_news_digest)
                await context.bot.send_message(chat_id=cid, text=digest.replace("**", "").replace("`", ""), reply_markup=gold_reply_keyboard())
            except Exception as e:
                await context.bot.send_message(chat_id=cid, text=f"⚠️ {e}", reply_markup=gold_reply_keyboard())
            return
        if t == "🔔 رادار Killzones":
            if cid in SUBSCRIBERS:
                SUBSCRIBERS.remove(cid); save_subs(SUBSCRIBERS)
                await update.message.reply_text("🔕 تم إيقاف الرادار.", reply_markup=gold_reply_keyboard())
            else:
                SUBSCRIBERS.add(cid); save_subs(SUBSCRIBERS)
                await update.message.reply_text("✅ تم تفعيل رادار Killzones!", reply_markup=gold_reply_keyboard())
            return
        tf_map = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1H": "1H", "4H": "4H", "1D": "1D", "1W": "1W", "1M": "1M"}
        if t in tf_map:
            sig, report = await asyncio.to_thread(analyze_gold, tf_map[t])
            if sig in ("CALL", "PUT"):
                sig = await asyncio.to_thread(verify_signal_with_gemini, "XAU/USD", tf_map[t], sig, report)
            if sig in ("CALL", "PUT"):
                bg(record_signal, "Zaqora", "XAU/USD", tf_map[t], sig, report)
            await send_signal_with_sticker(context.bot, cid, sig, report)
            return

    cid = update.effective_chat.id
    msg = update.message
    if msg.text and msg.text.strip().upper() in ("CALL", "PUT", "WAIT"):
        PENDING_MEDIA[cid] = msg.text.strip().upper()
        await msg.reply_text(f"📥 أرسل الآن الملصق أو الصورة الخاصة بإشارة **{PENDING_MEDIA[cid]}** لحفظها فوراً:", parse_mode="Markdown")
        return

    tag = (msg.caption or "").strip().upper() or PENDING_MEDIA.pop(cid, None)
    if tag not in ("CALL", "PUT", "WAIT"):
        return

    if msg.sticker:
        STICKERS[tag] = msg.sticker.file_id
        with open(STICKERS_PATH, "w", encoding="utf-8") as sf:
            json.dump(STICKERS, sf, ensure_ascii=False, indent=2)
        await msg.reply_text(f"✅ تم حفظ ملصق **{tag}** بنجاح في Zaqora!", parse_mode="Markdown")
    elif msg.photo:
        os.makedirs(os.path.expanduser("~/gold_bot/images"), exist_ok=True)
        photo_file = await msg.photo[-1].get_file()
        save_path = os.path.expanduser(f"~/gold_bot/images/{tag.lower()}.jpg")
        await photo_file.download_to_drive(save_path)
        await msg.reply_text(f"✅ تم حفظ صورة **{tag}** بنجاح في Zaqora!", parse_mode="Markdown")

async def auto_scanner_loop(app):
    while True:
        await asyncio.sleep(120)
        if not SUBSCRIBERS:
            continue
        try:
            # 1. فلتر ساعات الذروة فقط (Killzones بتوقيت أربيل/بغداد: 10:00-13:30 و 15:30-20:30)
            baghdad_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3)))
            hm = baghdad_now.hour * 60 + baghdad_now.minute
            in_london_kz = (10 * 60) <= hm <= (13 * 60 + 30)
            in_ny_kz = (15 * 60 + 30) <= hm <= (20 * 60 + 30)
            if not (in_london_kz or in_ny_kz):
                continue

            # 2. فلتر الحماية من الأخبار الحمراء (قبل وبعد الخبر بـ 20 دقيقة)
            news_chk = await asyncio.to_thread(check_gold_news_status, 20)
            if news_chk.get("danger"):
                continue

            # 3. شرط توافق فريمين معاً (5m + 15m)
            sig_5m, rep_5m = await asyncio.to_thread(analyze_gold, "5m")
            if sig_5m not in ("CALL", "PUT"):
                continue
            sig_15m, _ = await asyncio.to_thread(analyze_gold, "15m")
            if sig_5m != sig_15m:
                continue

            now = time.monotonic()
            if sig_5m != LAST_ALERT_SIG["sig"] or (now - LAST_ALERT_SIG["ts"]) > 1500:
                LAST_ALERT_SIG["sig"] = sig_5m
                LAST_ALERT_SIG["ts"] = now
                alert_text = "**🚨 رادار القناص (توافق 5m + 15m)**\n\n" + rep_5m
                bg(record_signal, "Zaqora_Radar", "XAU/USD", "5m", sig_5m, rep_5m)
                for cid in list(SUBSCRIBERS):
                    try:
                        await send_signal_with_sticker(app.bot, cid, sig_5m, alert_text)
                    except Exception:
                        pass
        except Exception as e:
            logging.error(f'Radar loop error: {e}')

async def post_init(app):
    asyncio.create_task(auto_scanner_loop(app))

def gold_reply_keyboard() -> ReplyKeyboardMarkup:
    rows = [
        ["1m", "5m", "15m"],
        ["30m", "1H", "4H"],
        ["1D", "1W", "1M"],
        ["🔔 رادار Killzones"],
    ]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if ADMIN_ID and update.effective_chat and update.effective_chat.id != ADMIN_ID:
        await update.message.reply_text('⛔ عذراً، هذا البوت خاص.')
        return
    if update.effective_chat:
        SUBSCRIBERS.add(update.effective_chat.id); save_subs(SUBSCRIBERS)
    if update.effective_chat:
        SUBSCRIBERS.add(update.effective_chat.id); save_subs(SUBSCRIBERS)
    await update.message.reply_text("Welcome to Zaqora", reply_markup=gold_reply_keyboard())

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    cid = query.message.chat_id

    if query.data == "gold_news":
        await query.answer("جاري جلب أخبار الذهب والتقويم الاقتصادي...")
        try:
            digest = await asyncio.to_thread(build_full_news_digest)
            clean_digest = digest.replace("**", "").replace("`", "")
            await context.bot.send_message(chat_id=cid, text=clean_digest, reply_markup=gold_reply_keyboard())
        except Exception as e:
            await context.bot.send_message(chat_id=cid, text=f"⚠️ تعذر جلب الأخبار حالياً: {e}", reply_markup=gold_reply_keyboard())
        return

    if query.data == "toggle_radar":
        if cid in SUBSCRIBERS:
            SUBSCRIBERS.remove(cid); save_subs(SUBSCRIBERS)
            await query.answer("تم إيقاف الرادار التلقائي")
        else:
            SUBSCRIBERS.add(cid); save_subs(SUBSCRIBERS)
            await query.answer("✅ تم تفعيل رادار الذهب التلقائي!")
        await query.message.edit_reply_markup(reply_markup=gold_reply_keyboard())
        return

    await query.answer("جاري تحليل الذهب...")
    mode = query.data.replace("gold_", "")
    sig, report = await asyncio.to_thread(analyze_gold, mode)
    if sig in ('CALL', 'PUT'):
        sig = await asyncio.to_thread(verify_signal_with_gemini, 'XAU/USD', mode, sig, report)
    await send_signal_with_sticker(context.bot, cid, sig, report)
    if sig in ('CALL', 'PUT'):
        bg(record_signal, 'Zaqora', 'XAU/USD', mode, sig, report)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if ADMIN_ID and update.effective_chat and update.effective_chat.id != ADMIN_ID:
        return
    import sqlite3
    conn = sqlite3.connect(os.path.expanduser("~/trades_history.db"))
    grouped = conn.execute("SELECT bot, tf, result, COUNT(*) FROM signals GROUP BY 1, 2, 3 ORDER BY 1, 2").fetchall()
    last5 = conn.execute("SELECT bot, symbol, tf, direction, entry_price, exit_price, result FROM signals ORDER BY id DESC LIMIT 5").fetchall()
    conn.close()

    summary = {}
    tot_w = tot_l = tot_p = tot_nd = 0
    for b, tf, res, cnt in grouped:
        key = f"{b} | {tf}"
        summary.setdefault(key, {"WIN": 0, "LOSS": 0, "PENDING": 0, "NO_DATA": 0})
        summary[key][res] = summary[key].get(res, 0) + cnt
        if res == "WIN": tot_w += cnt
        elif res == "LOSS": tot_l += cnt
        elif res == "PENDING": tot_p += cnt
        elif res == "NO_DATA": tot_nd += cnt

    tot_done = tot_w + tot_l
    overall_wr = (tot_w / tot_done * 100.0) if tot_done > 0 else 0.0
    lines = [
        "📊 **إحصائيات الأداء التفصيلية (التعادل 55.6%)**",
        "",
        f"✅ إجمالي الربح: **{tot_w}** | ❌ الخسارة: **{tot_l}**",
        f"⏳ قيد التقييم: **{tot_p}** | ⚠️ بدون بيانات: **{tot_nd}**",
        f"🎯 النسبة العامة: **{overall_wr:.1f}%** ({tot_w}/{tot_done})",
        "",
        "📂 الأداء حسب البوت والفريم (⚪ = أقل من 100 صفقة منتهية):",
    ]
    if not summary:
        lines.append("• لا توجد صفقات مسجلة بعد.")
    for k, d in summary.items():
        done = d["WIN"] + d["LOSS"]
        wr = (d["WIN"] / done * 100.0) if done > 0 else 0.0
        flag = "🟢" if wr >= 55.6 and done >= 100 else ("🔴" if done >= 100 else "⚪")
        lines.append(f"{flag} **{k}**: {wr:.1f}% ({d['WIN']}W / {d['LOSS']}L | ⏳{d['PENDING']})")

    lines.append("")
    lines.append("📌 **آخر 5 صفقات:**")
    for b, sym, tf, dr, ep, xp, r in last5:
        lines.append(f"• {sym} ({tf}) {dr}: {ep} -> {xp or '...'} [**{r}**]")

    await update.message.reply_text("\n".join(lines).replace("**", ""))

if __name__ == "__main__":
    app = ApplicationBuilder().token(BOT_TOKEN).connect_timeout(30).read_timeout(30).write_timeout(30).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(((filters.PHOTO | filters.Sticker.ALL) | filters.Sticker.ALL | (filters.TEXT & ~filters.COMMAND)), save_custom_media))
    print("Zaqora Gold Bot (All 9 Timeframes) is running...")
    app.run_polling(drop_pending_updates=True, )
