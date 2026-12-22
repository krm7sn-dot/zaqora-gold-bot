import logging
import urllib.parse
import os, re, json, time, datetime, urllib.parse, urllib.request
from gold_bot.provider import request_bytes, request_json, request_json_data
from gold_bot.config import current_engine_environment, engine_env_get

from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent
import xml.etree.ElementTree as ET

_CALENDAR_CACHE = {"ts": 0.0, "events": [], "available": False}
_HEADLINES_CACHE = {"ts": 0.0, "sentiment": "متوازن ⚖️"}
_PRICE_SNAP_CACHE = {"ts": 0.0, "text": ""}

BULLISH_WORDS = ["surge", "rally", "jump", "gain", "rise", "safe haven", "war", "conflict", "cut", "dovish", "inflation", "central bank", "buy", "record", "tension", "high", "bull"]
BEARISH_WORDS = ["drop", "fall", "dip", "plunge", "decline", "hawkish", "hike", "strong dollar", "sell", "outflow", "retreat", "pressure", "down", "bear"]

ARABIC_TITLES = {
    "Core CPI m/m": "مؤشر أسعار المستهلكين الأساسي",
    "CPI m/m": "مؤشر التضخم الشهري (CPI)",
    "CPI y/y": "مؤشر التضخم السنوي (CPI)",
    "Core PPI m/m": "مؤشر أسعار المنتجين الأساسي",
    "PPI m/m": "مؤشر أسعار المنتجين (PPI)",
    "Core PCE Price Index m/m": "مؤشر التضخم المفضل للفيدرالي (PCE)",
    "Non-Farm Employment Change": "تقرير الوظائف غير الزراعية (NFP)",
    "Unemployment Rate": "معدل البطالة الأمريكي",
    "Unemployment Claims": "طلبات إعانة البطالة الأسبوعية",
    "Federal Funds Rate": "قرار الفائدة الفيدرالية الأمريكية",
    "FOMC Statement": "بيان الاحتياطي الفيدرالي",
    "FOMC Press Conference": "المؤتمر الصحفي للفيدرالي",
    "Core Retail Sales m/m": "مبيعات التجزئة الأساسية",
    "Retail Sales m/m": "مبيعات التجزئة",
    "Advance GDP q/q": "الناتج المحلي الإجمالي",
    "ISM Manufacturing PMI": "مؤشر مديري المشتريات الصناعي",
    "ISM Services PMI": "مؤشر مديري المشتريات الخدمي",
    "ADP Non-Farm Employment Change": "وظائف القطاع الخاص (ADP)",
    "JOLTS Job Openings": "فرص العمل المتاحة (JOLTS)",
    "Philly Fed Manufacturing Index": "مؤشر فيلادلفيا الصناعي",
    "Empire State Manufacturing Index": "مؤشر إمباير ستيت الصناعي",
    "Revised UoM Consumer Sentiment": "ثقة المستهلك (جامعة ميشيغان)",
    "Prelim UoM Consumer Sentiment": "ثقة المستهلك الأولي (ميشيغان)",
    "Revised UoM Inflation Expectations": "توقعات التضخم (ميشيغان)",
    "Prelim UoM Inflation Expectations": "توقعات التضخم الأولية",
    "CB Consumer Confidence": "مؤشر ثقة المستهلك (CB)",
    "Building Permits": "تصاريح البناء الأمريكية",
    "Existing Home Sales": "مبيعات المنازل القائمة",
    "New Home Sales": "مبيعات المنازل الجديدة",
    "Industrial Production m/m": "الإنتاج الصناعي الأمريكي",
    "Flash Manufacturing PMI": "مؤشر مديري المشتريات الصناعي",
    "Flash Services PMI": "مؤشر مديري المشتريات الخدمي",
}

INVERSE_EVENTS = ["unemployment", "jobless", "claims"]
NUM_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]

def rtl(line: str) -> str:
    return f"\u200f{line}"

def ltr(val: str) -> str:
    return f"\u200e{val}\u200e"

def translate_title(en_title: str) -> str:
    for k, v in ARABIC_TITLES.items():
        if k.lower() == en_title.strip().lower():
            return v
    return en_title

def _parse_num(val_str: str):
    if not val_str: return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(val_str))
    try: return float(cleaned)
    except Exception: return None

def evaluate_news_impact(title: str, actual_str: str, forecast_str: str) -> str:
    act = _parse_num(actual_str)
    fore = _parse_num(forecast_str)
    if act is None or fore is None:
        return "⏳ بانتظار الصدور"
    is_inverse = any(w in title.lower() for w in INVERSE_EVENTS)
    if act == fore:
        return "⚖️ مطابق للتقدير (متوازن)"
    usd_positive = (act > fore) if not is_inverse else (act < fore)
    if usd_positive:
        return "🟢 إيجابي للدولار / 🔴 سلبي للذهب"
    return "🔴 سلبي للدولار / 🟢 إيجابي للذهب"

def _format_ar_time(dt_baghdad: datetime.datetime) -> str:
    period = "صباحاً" if dt_baghdad.hour < 12 else "مساءً"
    return f"{ltr(dt_baghdad.strftime('%I:%M'))} {period}"

def _format_remaining(mins: float) -> str:
    total_m = max(1, int(round(mins)))
    h, m = total_m // 60, total_m % 60
    parts = ([f"{h} ساعة"] if h > 0 else []) + ([f"{m} دقيقة"] if m > 0 else [])
    return " و ".join(parts) if parts else "أقل من دقيقة"

def _get_td_key() -> str:
    return (
        engine_env_get("TD_API_KEY", "", current_engine_environment("gold"))
        or engine_env_get("TWELVE_DATA_API_KEY", "", current_engine_environment("gold"))
    )

def get_gold_price_comparison() -> str:
    now = time.monotonic()
    if _PRICE_SNAP_CACHE["text"] and (now - _PRICE_SNAP_CACHE["ts"]) < 120:
        return _PRICE_SNAP_CACHE["text"]
    td_key = _get_td_key()
    if not td_key: return ""
    try:
        api_base = "https://api." + "twelvedata.com" + "/time_series?"
        params = urllib.parse.urlencode({"symbol": "XAU/USD", "interval": "1day", "outputsize": 3, "apikey": td_key, "timezone": "Asia/Baghdad"})
        req = urllib.request.Request(api_base + params, headers={"User-Agent": "Mozilla/5.0"})
        data = request_json("twelve_data", req, timeout=8)
        vals = data.get("values", [])
        if len(vals) >= 2:
            curr_p, prev_close = float(vals[0]["close"]), float(vals[1]["close"])
            diff = curr_p - prev_close
            pct = (diff / max(prev_close, 1.0)) * 100.0
            arrow = "🟢" if diff >= 0 else "🔴"
            txt = "\n".join([
                rtl(f"💰 السعر: {ltr(f'{curr_p:.2f}')} {arrow}"),
                rtl(f"📉 التغير: {ltr(f'{diff:+.2f}')} ({ltr(f'{pct:+.2f}%')})"),
                rtl(f"🏁 إغلاق الأمس: {ltr(f'{prev_close:.2f}')}")
            ])
            _PRICE_SNAP_CACHE.update({"ts": now, "text": txt})
            return txt
    except Exception: pass
    return ""

def _normalize_calendar_rows(data: list) -> list[dict]:
    """Validate source rows before selecting USD events."""
    rows = []
    for item in data:
        if not isinstance(item, dict):
            continue
        country, impact, title, date = (
            item.get("country"), item.get("impact"),
            item.get("title"), item.get("date"),
        )
        if (not isinstance(country, str) or len(country) != 3
                or not country.isalpha() or not country.isupper()
                or impact not in ("High", "Medium", "Low", "Holiday")
                or not isinstance(title, str) or not title.strip()
                or not isinstance(date, str) or len(date) < 16
                or date[10] not in ("T", " ")):
            continue
        try:
            stamp = datetime.datetime.fromisoformat(date.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=datetime.timezone.utc)
            stamp = stamp.astimezone(datetime.timezone.utc)
        except (ValueError, OverflowError, OSError):
            continue
        rows.append({**item, "date": stamp.isoformat()})
    return rows


def fetch_usd_calendar(force_fresh: bool = False) -> list[dict]:
    now = time.monotonic()
    ttl = 1800
    cache_age = now - float(_CALENDAR_CACHE.get("ts") or 0)

    if not force_fresh and _CALENDAR_CACHE.get("available") and 0 <= cache_age < ttl:
        return _CALENDAR_CACHE["events"]

    url = "https://nfs.faireconomy." + "media/ff_calendar_thisweek.json"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        data = request_json_data("economic_calendar", req, timeout=8)
        if not isinstance(data, list):
            raise ValueError("invalid calendar response")

        rows = _normalize_calendar_rows(data)
        if len(rows) != len(data):
            raise ValueError("calendar contains invalid rows")
        usd_events = [
            item for item in rows
            if item.get("country") == "USD"
            and item.get("impact") in ("High", "Medium")
        ]
        fetched_at = time.monotonic()
        _CALENDAR_CACHE.update({"ts": fetched_at, "events": usd_events, "available": True})
        return usd_events
    except ValueError:
        _CALENDAR_CACHE.update({"ts": 0.0, "events": [], "available": False})
        return []
    except Exception:
        cache_age = time.monotonic() - float(_CALENDAR_CACHE.get("ts") or 0)
        if _CALENDAR_CACHE.get("available") and 0 <= cache_age < ttl:
            return _CALENDAR_CACHE["events"]
        _CALENDAR_CACHE.update({"events": [], "available": False})
        return []


def get_hidden_market_sentiment() -> str:
    now = time.monotonic()
    if (now - _HEADLINES_CACHE["ts"]) < 900:
        return _HEADLINES_CACHE["sentiment"]
    feeds = [
        "https://news.google.com/rss/search?q=gold+price+OR+XAUUSD+OR+treasury+yields+when:4h&hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=federal+reserve+OR+interest+rate+OR+US+dollar+when:4h&hl=en-US&gl=US&ceid=US:en",
    ]
    bull_hits, bear_hits = 0, 0
    for feed_url in feeds:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
            root = ET.fromstring(request_bytes("market_news", req, timeout=5))
            for item in root.findall(".//item")[:8]:
                t_el = item.find("title")
                if t_el is not None and t_el.text:
                    t_low = t_el.text.lower()
                    if any(w in t_low for w in BULLISH_WORDS): bull_hits += 1
                    if any(w in t_low for w in BEARISH_WORDS): bear_hits += 1
        except Exception: continue
    sentiment = "صاعد للذهب 🟢" if bull_hits > bear_hits + 1 else ("هابط للذهب 🔴" if bear_hits > bull_hits + 1 else "متوازن ⚖️")
    _HEADLINES_CACHE.update({"ts": now, "sentiment": sentiment})
    return sentiment

def check_gold_news_status(danger_window_mins: int = 30) -> dict:
    events = fetch_usd_calendar(force_fresh=False)
    if not _CALENDAR_CACHE.get("available"):
        message = "⚠️ تعذر التحقق من التقويم الاقتصادي؛ تم إيقاف الإشارات احترازياً"
        return {
            "available": False,
            "danger": True,
            "message": message,
            "next_news": message,
            "today_list": [message],
        }
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    baghdad_tz = datetime.timezone(datetime.timedelta(hours=3))
    today_date = now_utc.astimezone(baghdad_tz).date()
    today_events, danger_msg = [], None

    for ev in events:
        date_str, raw_title = ev.get("date", ""), ev.get("title", "")
        if not date_str: continue
        try:
            ev_dt = datetime.datetime.fromisoformat(date_str).astimezone(datetime.timezone.utc)
            ev_baghdad_dt = ev_dt.astimezone(baghdad_tz)
            diff_mins = (ev_dt - now_utc).total_seconds() / 60.0
            in_danger_window = -danger_window_mins <= diff_mins <= danger_window_mins
            if not in_danger_window and (ev_baghdad_dt.date() != today_date or diff_mins < -15):
                continue
            ar_title = translate_title(raw_title)
            first_danger = ev.get("impact") == "High" and in_danger_window and not danger_msg
            if first_danger:
                danger_msg = f"🚨 {ar_title} 🇺🇸"
            ar_time = _format_ar_time(ev_baghdad_dt)
            impact = ev.get("impact", "Medium")
            prev_val = ltr(ev.get("previous")) if ev.get("previous") else "—"
            fore_val = ltr(ev.get("forecast")) if ev.get("forecast") else "—"
            raw_act = (ev.get("actual") or "").strip()
            act_val = ltr(raw_act) if raw_act else "بانتظار الصدور"

            if first_danger:
                if diff_mins > 0:
                    danger_msg = f"🚨 تنبيه : {ar_title} بعد {_format_remaining(diff_mins)} 🇺🇸"
                else:
                    res_inline = evaluate_news_impact(raw_title, raw_act, ev.get("forecast") or "")
                    danger_msg = f"🟥 صدر الآن : {ar_title} ({act_val}) ← {res_inline}"

            today_events.append({"dt": ev_baghdad_dt, "diff_mins": diff_mins, "impact": impact, "ar_time": ar_time, "ar_title": ar_title, "raw_title": raw_title, "prev": prev_val, "fore": fore_val, "act": act_val, "raw_act": raw_act, "raw_fore": ev.get("forecast") or ""})
        except Exception: continue

    today_events.sort(key=lambda x: x["dt"])
    blocks = []
    for idx, item in enumerate(today_events):
        num = NUM_EMOJIS[idx] if idx < len(NUM_EMOJIS) else f"{idx+1}."
        dot = "🔴" if item["impact"] == "High" else "🟠"
        res_txt = evaluate_news_impact(item["raw_title"], item["raw_act"], item["raw_fore"])
        blocks.append("\n".join([
            rtl(f"{num} {item['ar_title']} {dot}"),
            rtl(f"⏰ الوقت: {item['ar_time']}"),
            rtl(f"• السابق: {item['prev']}"),
            rtl(f"• التقدير: {item['fore']}"),
            rtl(f"• الحالي: {item['act']}"),
            rtl(f"🧭 النتيجة: {res_txt}")
        ]))

    today_list = ["\n\n".join(blocks)] if blocks else [rtl("✅ لا توجد بيانات اقتصادية مؤثرة لهذا اليوم.")]
    up_high = [x for x in today_events if x["impact"] == "High" and x["diff_mins"] > 0]
    next_str = danger_msg if danger_msg else (f"📰 القادم : {up_high[0]['ar_title']} ({up_high[0]['ar_time']}) | بعد {_format_remaining(up_high[0]['diff_mins'])}" if up_high else "📰 لا توجد بيانات حمراء متبقية اليوم")
    return {"available": True, "danger": bool(danger_msg), "message": danger_msg or "✅ الأجواء الإخبارية آمنة حالياً", "next_news": next_str, "today_list": today_list}

def check_realtime_news_alerts(sent_registry: dict) -> list[str]:
    events = fetch_usd_calendar(force_fresh=True)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    baghdad_tz = datetime.timezone(datetime.timedelta(hours=3))
    alerts = []
    for ev in events:
        date_str, raw_title = ev.get("date", ""), ev.get("title", "")
        if not date_str or not raw_title: continue
        try:
            ev_dt = datetime.datetime.fromisoformat(date_str).astimezone(datetime.timezone.utc)
            diff_mins = (ev_dt - now_utc).total_seconds() / 60.0
            ev_key, ar_title = f"{raw_title}_{date_str}", translate_title(raw_title)
            ar_time = _format_ar_time(ev_dt.astimezone(baghdad_tz))
            if 0.5 <= diff_mins <= 5.5 and f"PRE_{ev_key}" not in sent_registry:
                sent_registry[f"PRE_{ev_key}"] = time.monotonic()
                alerts.append("\n".join([rtl(f"⏳ تنبيه: {ar_title}"), rtl(f"⏰ التوقيت: {ar_time}"), rtl("🚨 متبقي أقل من 5 دقائق 🇺🇸")]))
            act_val = (ev.get("actual") or "").strip()
            if -15.0 <= diff_mins <= 1.0 and act_val and f"POST_{ev_key}" not in sent_registry:
                sent_registry[f"POST_{ev_key}"] = time.monotonic()
                prev_v = ltr(ev.get("previous")) if ev.get("previous") else "—"
                fore_v = ltr(ev.get("forecast")) if ev.get("forecast") else "—"
                res_txt = evaluate_news_impact(raw_title, act_val, ev.get("forecast") or "")
                alerts.append("\n".join([
                    rtl("🟥 صدر الآن | 🇺🇸 أمريكا"),
                    rtl(f"⭕ {ar_title}"),
                    "",
                    rtl(f"• السابق: {prev_v}"),
                    rtl(f"• التقدير: {fore_v}"),
                    rtl(f"• الحالي: {ltr(act_val)}"),
                    rtl(f"🧭 النتيجة: {res_txt}")
                ]))
        except Exception: continue
    return alerts

def build_full_news_digest() -> str:
    cal = check_gold_news_status(30)
    sentiment = get_hidden_market_sentiment()
    price_box = get_gold_price_comparison()
    today_str = "\n".join(cal["today_list"])
    return "\n".join([
        rtl("🌍 غرفة أخبار الذهب (XAU/USD)"),
        "",
        price_box,
        rtl(f"🧠 المعنويات: {sentiment}"),
        "",
        rtl("📅 أجندة اليوم (توقيت أربيل/بغداد):"),
        "",
        today_str,
        "",
        rtl(f"🚦 الحالة: {cal['message']}")
    ])

_SENT_PRE_ALERTS = set()
_SENT_ACTUAL_ALERTS = set()

def get_live_news_alerts() -> list:
    alerts = []
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_baghdad = now_utc + datetime.timedelta(hours=3)
    today_str = now_baghdad.strftime("%Y-%m-%d")
    events = fetch_usd_calendar(force_fresh=False)
    # تحديث سريع كل 45 ثانية عند اقتراب موعد أي خبر
    for ev in events:
        dt_str = ev.get("date", "")
        if not dt_str:
            continue
        try:
            ev_utc = datetime.datetime.fromisoformat(dt_str)
            diff_mins = (ev_utc - now_utc).total_seconds() / 60.0
            if -10 <= diff_mins <= 6:
                events = fetch_usd_calendar(force_fresh=True)
                break
        except Exception:
            continue

    for ev in events:
        impact = ev.get("impact", "")
        if impact not in ("High", "Medium", "Low"):
            continue
        dt_str = ev.get("date", "")
        title_en = ev.get("title", "")
        if not dt_str or not title_en:
            continue
        try:
            ev_utc = datetime.datetime.fromisoformat(dt_str)
        except Exception:
            continue
        ev_baghdad = ev_utc + datetime.timedelta(hours=3)
        diff_mins = (ev_utc - now_utc).total_seconds() / 60.0
        title_ar = translate_title(title_en)
        ev_id = f"{today_str}_{title_en}_{ev_baghdad.strftime('%H:%M')}"
        imp_dot = "🔴" if impact == "High" else ("🟠" if impact == "Medium" else "🟡")

        # 1. تنبيه قبل الخبر بـ 5 دقائق (بين دقيقة و 6 دقائق قبل الموعد)
        if 0.5 <= diff_mins <= 6.0 and ev_id not in _SENT_PRE_ALERTS:
            _SENT_PRE_ALERTS.add(ev_id)
            mins_left = max(1, int(round(diff_mins)))
            msg = (
                f"🔴 #تنبيه :\n\n"
                f"• أخبار الدولار الأمريكي المهمة بعد {mins_left} دقائق .. 🇺🇸\n"
                f"{imp_dot} {title_ar} (الساعة {ev_baghdad.strftime('%H:%M')} بتوقيت أربيل)"
            )
            alerts.append(msg)

        # 2. إشعار لحظة صدور النتيجة الفعلية (actual)
        actual = (ev.get("actual") or "").strip()
        forecast = (ev.get("forecast") or "").strip() or "-"
        previous = (ev.get("previous") or "").strip() or "-"
        if -5 <= diff_mins <= 0.2 and ev_id not in _SENT_ACTUAL_ALERTS:
            _SENT_ACTUAL_ALERTS.add(ev_id)
            if actual:
                verdict = evaluate_news_impact(title_en, actual, forecast)
                msg = (
                    f"🚨 عاجل صدر الآن :\n\n"
                    f"⚠️ أمريكا - 🇺🇸\n"
                    f"{imp_dot} {title_ar}\n\n"
                    f"➖ السابق : {previous}\n"
                    f"➖ التقدير : {forecast}\n"
                    f"◼️ الحالي : {actual}\n\n"
                    f"⬅️ النتيجة : {verdict}"
                )
            else:
                msg = (
                    f"🚨 صدر الآن موعد الخبر :\n\n"
                    f"⚠️ أمريكا - 🇺🇸\n"
                    f"{imp_dot} {title_ar}\n\n"
                    f"➖ السابق : {previous}\n"
                    f"➖ التقدير : {forecast}\n\n"
                    f"⚡ راقب سيولة الذهب الآن!"
                )
            alerts.append(msg)
    return alerts

import xml.etree.ElementTree as ET
import html

_SEEN_BREAKING_PATH = str(_BASE_DIR / "data" / "seen_breaking.json")

def _load_seen_breaking() -> list:
    try:
        return json.load(open(_SEEN_BREAKING_PATH, encoding="utf-8")) if os.path.exists(_SEEN_BREAKING_PATH) else []
    except Exception:
        return []

def _save_seen_breaking(items: list) -> None:
    try:
        Path(_SEEN_BREAKING_PATH).parent.mkdir(parents=True, exist_ok=True)
        tmp = _SEEN_BREAKING_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items[-150:], f, ensure_ascii=False)
        os.replace(tmp, _SEEN_BREAKING_PATH)
    except Exception as exc:
        logging.warning("Could not save seen-news cache: %s", exc)

def _tr_en_to_ar(text: str) -> str:
    try:
        q = urllib.parse.quote(text[:450])
        u = "https://" + "api" + "." + "mymemory" + "." + "translated" + "." + "net/get?q=" + q + "&langpair=en|ar"
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        data = request_json_data("news_translation", req, timeout=8)
        tr = data.get("responseData", {}).get("translatedText", "")
        if tr and tr.lower() != text.lower():
            return tr
    except Exception as e:
        print("TR_ERR:", e)
    return text

def _analyze_gold_headline(title_low: str) -> str:
    bullish_kw = ["gold rises", "gold gains", "gold surges", "gold jumps", "rate cut", "dovish", "inflation cools", "inflation slows", "yields fall", "yields drop", "dollar falls", "dollar weakens", "war", "attack", "tariff", "safe haven", "recession", "unemployment rises"]
    bearish_kw = ["gold falls", "gold drops", "gold slips", "gold slides", "rate hike", "hawkish", "yields rise", "yields surge", "yields climb", "treasury yields", "dollar rises", "dollar surges", "dollar strengthens", "hot inflation", "strong jobs", "hold rates", "higher for longer"]
    for k in bullish_kw:
        if k in title_low:
            return "🟢 داعم لصعود الذهب 🥇"
    for k in bearish_kw:
        if k in title_low:
            return "🔴 ضاغط لهبوط الذهب 📉"
    return "⚡ خبر مؤثر — راقب حركة XAU/USD"

_LAST_RSS_CHECK = {"ts": 0.0}

def get_breaking_gold_news() -> list:
    now_ts = time.time()
    if now_ts - _LAST_RSS_CHECK["ts"] < 60:
        return []
    _LAST_RSS_CHECK["ts"] = now_ts

    feeds = [
        "https://news.google.com/rss/search?q=gold+price+OR+XAUUSD+OR+treasury+yields+when:4h&hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/search?q=federal+reserve+OR+interest+rate+OR+US+dollar+when:4h&hl=en-US&gl=US&ceid=US:en",
    ]
    gold_kw = [
        "gold", "xau", "fed", "powell", "fomc", "yield", "treasury",
        "inflation", "cpi", "pce", "interest rate", "rate cut", "rate hike",
        "dollar", "dxy", "nonfarm", "nfp", "payroll", "geopolitical", "tariff"
    ]
    seen = _load_seen_breaking()
    new_alerts = []
    updated_seen = False

    for feed_url in feeds:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
            xml_bytes = request_bytes("market_news", req, timeout=8)
            root = ET.fromstring(xml_bytes)
            items = root.findall(".//item")[:6]
            for it in items:
                title_el = it.find("title")
                link_el = it.find("link")
                desc_el = it.find("description")
                if title_el is None or not title_el.text:
                    continue
                raw_title = html.unescape(title_el.text.strip())
                uid = (link_el.text.strip() if (link_el is not None and link_el.text) else raw_title)[:180]
                if uid in seen:
                    continue
                seen.append(uid)
                updated_seen = True

                low = raw_title.lower()
                if not any(k in low for k in gold_kw):
                    continue

                raw_desc = ""
                if desc_el is not None and desc_el.text:
                    clean_d = re.sub(r"<[^>]+>", " ", html.unescape(desc_el.text)).strip()
                    raw_desc = re.sub(r"\s+", " ", clean_d)[:240]

                ar_title = _tr_en_to_ar(raw_title)
                ar_desc = _tr_en_to_ar(raw_desc) if len(raw_desc) > 25 else ""
                verdict = _analyze_gold_headline(low)

                msg = f"🚨 عاجل | {ar_title}\n"
                if ar_desc:
                    msg += f"\n{ar_desc}\n"
                msg += f"\n⬅️ التأثير المتوقع: {verdict}"
                new_alerts.append(msg)
                if len(new_alerts) >= 2:
                    break
        except Exception:
            continue
        if len(new_alerts) >= 2:
            break

    if updated_seen:
        _save_seen_breaking(seen)
    return new_alerts

_LAST_CAL_LIVE_CHECK = {"ts": 0.0}

def _get_live_xau_price() -> str:
    try:
        u = "https://" + "query1" + "." + "finance" + "." + "yahoo" + "." + "com/v8/finance/chart/GC=F?interval=1m&range=1d"
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        data = request_json_data("gold_quote", req, timeout=5)
        meta = data["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice")
        if price:
            return f"{float(price):.2f}$"
    except Exception:
        pass
    return ""

def get_zaqora_exclusive_calendar() -> list:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_baghdad = now_utc + datetime.timedelta(hours=3)
    today_str = now_baghdad.strftime("%Y-%m-%d")
    now_ts = time.time()

    events = fetch_usd_calendar(force_fresh=False)
    # فحص فائق السرعة كل 15 ثانية عند اقتراب موعد أي خبر اقتصادي
    near_event = False
    for ev in events:
        dt_str = ev.get("date", "")
        if not dt_str:
            continue
        try:
            ev_utc = datetime.datetime.fromisoformat(dt_str)
            diff_m = (ev_utc - now_utc).total_seconds() / 60.0
            if -15 <= diff_m <= 6:
                near_event = True
                break
        except Exception:
            continue

    if near_event and (now_ts - _LAST_CAL_LIVE_CHECK["ts"] >= 15):
        _LAST_CAL_LIVE_CHECK["ts"] = now_ts
        events = fetch_usd_calendar(force_fresh=True)

    seen = _load_seen_breaking()
    alerts = []
    updated = False

    for ev in events:
        impact = ev.get("impact", "")
        if impact not in ("High", "Medium", "Low"):
            continue
        dt_str = ev.get("date", "")
        title_en = ev.get("title", "")
        if not dt_str or not title_en:
            continue
        try:
            ev_utc = datetime.datetime.fromisoformat(dt_str)
        except Exception:
            continue

        ev_baghdad = ev_utc + datetime.timedelta(hours=3)
        diff_mins = (ev_utc - now_utc).total_seconds() / 60.0
        title_ar = translate_title(title_en)
        imp_dot = "🔴" if impact == "High" else ("🟠" if impact == "Medium" else "🟡")
        base_id = f"cal_{today_str}_{title_en}_{ev_baghdad.strftime('%H:%M')}"

        # 1. تحذير حصري قبل الخبر بـ 5 دقائق بتوقيت أربيل
        pre_id = base_id + "_pre"
        if 0.5 <= diff_mins <= 5.5 and pre_id not in seen:
            seen.append(pre_id)
            updated = True
            mins_left = max(1, int(round(diff_mins)))
            gold_now = _get_live_xau_price()
            gold_line = f"\n💰 سعر الذهب الحالي: {gold_now}" if gold_now else ""
            msg = (
                f"⚠️ تنبيه Zaqora الحصري :\n\n"
                f"🇺🇸 خبر أمريكي مؤثر بعد {mins_left} دقائق (الساعة {ev_baghdad.strftime('%H:%M')} بتوقيت أربيل)\n"
                f"{imp_dot} {title_ar}{gold_line}\n\n"
                f"🛡️ أمّن صفقاتك وانتظر إغلاق شمعة الخبر!"
            )
            alerts.append(msg)

        # 2. النتيجة اللحظية فور صدور الخبر + سعر الذهب الحي
        act_id = base_id + "_act"
        actual = (ev.get("actual") or "").strip()
        forecast = (ev.get("forecast") or "").strip() or "-"
        previous = (ev.get("previous") or "").strip() or "-"
        if -15 <= diff_mins <= 0.2 and act_id not in seen:
            if actual or diff_mins <= -0.5:
                seen.append(act_id)
                updated = True
                gold_now = _get_live_xau_price()
                gold_line = f"\n🥇 سعر الذهب لحظة الخبر: {gold_now}" if gold_now else ""
                if actual:
                    verdict = evaluate_news_impact(title_en, actual, forecast)
                    msg = (
                        f"🚨 عاجل من Zaqora | صدر الآن :\n\n"
                        f"🇺🇸 {imp_dot} {title_ar}\n\n"
                        f"➖ السابق : {previous}\n"
                        f"➖ التقدير : {forecast}\n"
                        f"◼️ الفعلي : {actual}\n\n"
                        f"⬅️ التقييم : {verdict}{gold_line}"
                    )
                else:
                    msg = (
                        f"🚨 عاجل من Zaqora | دخل وقت الخبر :\n\n"
                        f"🇺🇸 {imp_dot} {title_ar}\n\n"
                        f"➖ السابق : {previous}\n"
                        f"➖ التقدير : {forecast}{gold_line}\n\n"
                        f"⚡ راقب السيولة وكسر القمم/القيعان الآن!"
                    )
                alerts.append(msg)

    if updated:
        _save_seen_breaking(seen)
    return alerts


