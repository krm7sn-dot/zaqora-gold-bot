with open("/data/data/com.termux/files/home/gold_bot/news_filter.py", "r", encoding="utf-8") as f:
    code = f.read()

start_idx = code.find("def check_gold_news_status(danger_window_mins: int = 30) -> dict:")
end_idx = code.find("def check_realtime_news_alerts(sent_registry: dict) -> list[str]:")

new_func = '''def _format_remaining(mins: float) -> str:
    total_m = max(1, int(round(mins)))
    days = total_m // 1440
    rem_h = (total_m % 1440) // 60
    rem_m = total_m % 60
    parts = []
    if days > 0:
        parts.append(f"{days} يوم")
    if rem_h > 0:
        parts.append(f"{rem_h} ساعة")
    if rem_m > 0:
        parts.append(f"{rem_m} دقيقة")
    return " و ".join(parts) if parts else "أقل من دقيقة"

def check_gold_news_status(danger_window_mins: int = 30) -> dict:
    events = fetch_usd_calendar(force_fresh=False)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    baghdad_tz = datetime.timezone(datetime.timedelta(hours=3))

    upcoming_items = []
    danger_msg = None

    for ev in events:
        date_str = ev.get("date", "")
        raw_title = ev.get("title", "")
        ar_title = translate_title(raw_title)
        impact = ev.get("impact", "Medium")
        prev_val = ev.get("previous") or "—"
        fore_val = ev.get("forecast") or "—"
        act_val = ev.get("actual") or "بانتظار الصدور"

        if not date_str:
            continue
        try:
            ev_dt = datetime.datetime.fromisoformat(date_str).astimezone(datetime.timezone.utc)
            diff_mins = (ev_dt - now_utc).total_seconds() / 60.0
            ev_baghdad = ev_dt.astimezone(baghdad_tz).strftime("%I:%M %p")

            if impact == "High" and -danger_window_mins <= diff_mins <= danger_window_mins and not danger_msg:
                if diff_mins > 0:
                    danger_msg = f"🚨 تنبيه : {ar_title} بعد {_format_remaining(diff_mins)} .. 🇺🇸"
                else:
                    res_line = evaluate_news_impact(raw_title, act_val, fore_val)
                    danger_msg = f"🟥 صدر الآن : {ar_title} | الحالي: {act_val} ({res_line})"

            if diff_mins > 0:
                rem_str = _format_remaining(diff_mins)
                icon = "🟥" if impact == "High" else "🟧"
                block = (
                    f"{icon} {ev_baghdad} — {ar_title}\\n"
                    f"⏳ المتبقي : {rem_str}\\n"
                    f"▪️ السابق : {prev_val}\\n"
                    f"▪️ التقدير : {fore_val}\\n"
                    f"↙️ الحالي : {act_val}"
                )
                upcoming_items.append((diff_mins, impact, ar_title, ev_baghdad, fore_val, block))
        except Exception:
            continue

    upcoming_items.sort(key=lambda x: x[0])
    today_list = [x[5] for x in upcoming_items[:5]]
    high_upcoming = [x for x in upcoming_items if x[1] == "High"]

    if danger_msg:
        next_str = danger_msg
    elif high_upcoming:
        top = high_upcoming[0]
        next_str = f"📰 الخبر القادم : {top[2]} ({top[3]}) | المتبقي: {_format_remaining(top[0])}"
    else:
        next_str = "📰 لا توجد بيانات أمريكية حمراء متبقية هذا الأسبوع"

    return {
        "danger": bool(danger_msg),
        "message": danger_msg if danger_msg else "✅ الأجواء الإخبارية آمنة حالياً",
        "next_news": next_str,
        "today_list": today_list if today_list else ["• لا توجد بيانات أمريكية قادمة حالياً."]
    }

'''

with open("/data/data/com.termux/files/home/gold_bot/news_filter.py", "w", encoding="utf-8") as f:
    f.write(code[:start_idx] + new_func + code[end_idx:])
print("PATCH APPLIED!")
