from news_radar import get_live_market_news
import os, json, urllib.request

def verify_signal_with_gemini(symbol: str, tf: str, signal: str, context_text: str) -> str:
    if signal not in ("CALL", "PUT"):
        return signal
    env_path = os.path.expanduser("~/.gemini_env")
    api_key = ""
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                if "GEMINI_API_KEY" in line:
                    api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not api_key:
        return signal

    live_news = get_live_market_news()
    prompt = (
        f"أنت مدقق إشارات تداول خوارزمي صارم للخيارات الثنائية (فريم {tf} على {symbol}).\n"
        f"الإشارة المقترحة: {signal}\n"
        f"بيانات التحليل الفني والسيولة: {context_text[:500]}\n"
        f"آخر الأخبار العاجلة والجيوسياسية وأخبار الطاقة والفيدرالي:\n{live_news}\n"
        "إذا كانت الإشارة منطقية ومتوافقة مع إغلاق الشمعة وسحب السيولة، أجب بكلمة واحدة فقط: APPROVE\n"
        "إذا كانت مخاطرة أو اختراقاً وهمياً أو متعارضة مع الاتجاه، أجب بكلمة واحدة فقط: REJECT"
    )
    url = "https://googleapis.com" + f"{api_key}"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            ans = data["candidates"][0]["content"]["parts"][0]["text"].strip().upper()
            if "REJECT" in ans:
                return "WAIT"
    except Exception:
        pass
    return signal
