import time
import urllib.request
from gold_bot.provider import request_bytes
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

_CACHE = {"ts": 0, "headlines": []}
KEYWORDS = (
    "gold", "xau", "trump", "white house", "tariff", "tariffs", "trade war", "jerome powell", "bullion", "fed", "powell", "fomc", "cpi", "inflation", "nfp",
    "oil", "crude", "brent", "tanker", "hormuz", "red sea", "bab el-mandeb",
    "strike", "attack", "missile", "war", "escalation", "ceasefire", "sanctions",
    "treasury", "yields", "dollar", "dxy", "ecb", "boj"
)

FEEDS = [
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "https://www.fxstreet.com/rss/news",
]

def _parse_feed_items(xml_data, source, fetched_at):
    try:
        root = ET.fromstring(xml_data)
    except (ET.ParseError, TypeError, ValueError):
        return []

    output = []
    seen = set()

    for item in root.findall(".//item")[:15]:
        title_el = item.find("title")
        date_el = item.find("pubDate")
        link_el = item.find("link")

        if title_el is None or not title_el.text:
            continue
        if date_el is None or not date_el.text:
            continue

        title = title_el.text.strip()[:300]
        if not title or not any(k in title.lower() for k in KEYWORDS):
            continue

        try:
            published = parsedate_to_datetime(date_el.text.strip())
            if published is None or published.tzinfo is None:
                continue
            published_at = published.timestamp()
        except (TypeError, ValueError, OverflowError):
            continue

        age = fetched_at - published_at
        if age < -300 or age > 21600:
            continue

        raw_url = (link_el.text or "").strip() if link_el is not None else ""
        source_url = ""
        try:
            parsed_url = urlparse(raw_url)
            if parsed_url.scheme.lower() in {"http", "https"} and parsed_url.netloc:
                source_url = parsed_url.geturl().split("#", 1)[0]
        except (TypeError, ValueError):
            source_url = ""
        normalized_title = " ".join(
            "".join(ch.lower() if ch.isalnum() else " " for ch in title).split()
        )
        key = source_url or normalized_title
        if not key or key in seen:
            continue
        seen.add(key)
        lowered = title.casefold()
        topic = (
            "geopolitics" if any(word in lowered for word in ("war", "strike", "attack", "missile", "sanction", "tariff", "hormuz", "red sea"))
            else "central_bank" if any(word in lowered for word in ("fed", "fomc", "powell", "ecb", "boj", "central bank"))
            else "inflation" if any(word in lowered for word in ("cpi", "inflation", "pce"))
            else "employment" if any(word in lowered for word in ("nfp", "payroll", "employment", "jobs"))
            else "commodities" if any(word in lowered for word in ("gold", "bullion", "xau", "oil", "crude", "brent"))
            else "markets"
        )
        output.append({
            "title": title,
            "source": str(source)[:120],
            "url": source_url or None,
            "topic": topic,
            "evidence_type": "headline_only",
            "published_at": published_at,
            "fetched_at": fetched_at,
        })

        if len(output) >= 8:
            break

    return output


def get_live_market_news() -> str:
    now = time.time()
    cached = _CACHE.get("headlines", [])
    cache_ts = float(_CACHE.get("ts", 0) or 0)
    cache_age = now - cache_ts

    if 0 <= cache_age < 180:
        if cached:
            return "\n".join(
                f"- {x.get('title', '')}" if isinstance(x, dict) else str(x)
                for x in cached
            )
        return "لا توجد أخبار عاجلة استثنائية حالياً."

    matched = []
    seen = set()
    successful_fetch = False

    for url in FEEDS:
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"}
            )
            xml_data = request_bytes("market_news", req, timeout=5)

            successful_fetch = True
            fetched_at = time.time()
            source = urlparse(url).hostname or ""
            records = _parse_feed_items(xml_data, source, fetched_at)

            for record in records:
                key = record.get("url") or " ".join(
                    "".join(ch.lower() if ch.isalnum() else " " for ch in record["title"]).split()
                )
                if key not in seen:
                    seen.add(key)
                    matched.append(record)
        except Exception:
            continue

    if successful_fetch:
        _CACHE["ts"] = time.time()
        _CACHE["headlines"] = matched[:8]
        current = _CACHE["headlines"]
        if current:
            return "\n".join(f"- {x['title']}" for x in current)
        return "لا توجد أخبار عاجلة استثنائية حالياً."

    # Do not expose expired headlines when every feed is unavailable.
    if 0 <= time.time() - cache_ts < 180 and cached:
        return "\n".join(
            f"- {x.get('title', '')}" if isinstance(x, dict) else str(x)
            for x in cached
        )

    return "لا توجد أخبار عاجلة استثنائية حالياً."

