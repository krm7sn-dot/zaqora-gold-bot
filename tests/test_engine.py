import os, sys, time
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import gold_bot as gb
import news_filter as nf
from gold_ultra_engine import GoldUltraEngine

t0 = time.time()
candles = gb.fetch_gold_candles("15min", 120)
eng = GoldUltraEngine(candles, candles).evaluate_gold()
news = nf.check_gold_news_status(30)
print(f"⚡ زمن الفحص: {time.time()-t0:.2f}s | الإشارة: {eng['signal']} ({eng['confidence']}%) | الأخبار: {news['message']}")
