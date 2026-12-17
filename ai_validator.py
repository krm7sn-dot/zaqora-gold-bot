import os, json, urllib.request
from news_radar import get_live_market_news

def _load_keys():
    env_path = os.path.expanduser("~/.gemini_env")
    keys = {"GEMINI_API_KEY": "", "OPENROUTER_API_KEY": ""}
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                for k in keys:
                    if line.startswith(k):
                        keys[k] = line.split("=", 1)[1].strip().strip('"').strip("'")
    return keys

def _ask_openrouter(api_key: str, prompt: str) -> str:
    if not api_key:
        return "APPROVE"
    url = "https://" + "openrouter.ai/api/v1/chat/completions"
    payload = json.dumps({
        "model": "openrouter/free",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 10
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://github.com",
        "X-Title": "TradingSignalBot"
    })
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip().upper()
    except Exception:
        return "APPROVE"

def _ask_gemini(api_key: str, prompt: str) -> str:
    if not api_key:
        return "APPROVE"
    url = "https://" + f"googleapis.com{api_key}"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"].strip().upper()
    except Exception:
        return "APPROVE"

def verify_signal_with_gemini(symbol: str, tf: str, signal: str, context_text: str) -> str:
    if signal not in ("CALL", "PUT"):
        return signal

    keys = _load_keys()
    live_news = get_live_market_news()

    # 1. القاضي الأول (OpenRouter AI): متخصص في تحليل الزخم، السيولة، وإغلاق الشموع
    tech_prompt = (
        f"أنت محلل فني كمي متخصص في كشف فخاخ السيولة والزخم لفريم {tf} على {symbol}. الإشارة: {signal}.\n"
        f"بيانات المؤشرات والسيولة: {context_text[:450]}\n"
        "هل الزخم وإغلاق الشمعة يدعمان الدخول بأمان؟ أجب بكلمة واحدة فقط: APPROVE أو REJECT"
    )
    if "REJECT" in _ask_openrouter(keys["OPENROUTER_API_KEY"], tech_prompt):
        return "WAIT"

    # 2. القاضي الثاني (Google Gemini AI): متخصص في الأخبار الجيوسياسية والاقتصادية
    news_prompt = (
        f"أنت محلل أخبار ومخاطر للأسواق ({symbol} فريم {tf}). الإشارة المقترحة: {signal}.\n"
        f"آخر الأخبار العاجلة (الفيدرالي، ترامب، النفط، هرمز، باب المندب):\n{live_news}\n"
        "هل تتعارض الأخبار العاجلة مع هذه الإشارة؟ أجب بكلمة واحدة فقط: APPROVE أو REJECT"
    )
    if "REJECT" in _ask_gemini(keys["GEMINI_API_KEY"], news_prompt):
        return "WAIT"

    return signal
