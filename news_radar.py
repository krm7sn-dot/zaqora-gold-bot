import time, urllib.request, xml.etree.ElementTree as ET

_CACHE = {"ts": 0, "headlines": []}
KEYWORDS = (
    "gold", "xau", "trump", "white house", "tariff", "tariffs", "trade war", "jerome powell", "bullion", "fed", "powell", "fomc", "cpi", "inflation", "nfp",
    "oil", "crude", "brent", "tanker", "hormuz", "red sea", "bab el-mandeb",
    "strike", "attack", "missile", "war", "escalation", "ceasefire", "sanctions",
    "treasury", "yields", "dollar", "dxy", "ecb", "boj"
)

FEEDS = [
    "https://" + "cnbc.com",
    "https://" + "cnbc.com",
    "https://" + "fxstreet.com"
]

def get_live_market_news() -> str:
    now = time.time()
    if now - _CACHE["ts"] < 180 and _CACHE["headlines"]:
        return "\n".join(_CACHE["headlines"])

    matched = []
    for url in FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item")[:15]:
                title_el = item.find("title")
                if title_el is not None and title_el.text:
                    t = title_el.text.strip()
                    if any(k in t.lower() for k in KEYWORDS):
                        if t not in matched:
                            matched.append(f"- {t}")
        except Exception:
            continue

    if matched:
        _CACHE["ts"] = now
        _CACHE["headlines"] = matched[:8]
    return "\n".join(_CACHE["headlines"]) if _CACHE["headlines"] else "لا توجد أخبار عاجلة استثنائية حالياً."
