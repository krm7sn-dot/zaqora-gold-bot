import datetime as dt

from gold_bot.gold_ultra_engine import GoldUltraEngine
from gold_bot.market_data import normalize_candles

UTC = dt.timezone.utc


def _bars(count=70, now=None):
    now = now or dt.datetime(2026, 12, 21, 12, 0, tzinfo=UTC).timestamp()
    start = now - (count + 2) * 300
    rows = []
    for index in range(count):
        stamp = dt.datetime.fromtimestamp(start + index * 300, UTC)
        close = 2650.0 + index * 0.1
        rows.append({
            "datetime": stamp.isoformat().replace("+00:00", "Z"),
            "open": close - 0.1, "high": close + 0.2,
            "low": close - 0.2, "close": close,
            "volume": 12.75, "volume_source": "exchange_real",
        })
    return normalize_candles(rows, "5min", now=now)


def test_gold_engine_volume_profile_rejects_synthetic_volume():
    clean = _bars()
    synthetic = [dict(row, volume_source="synthetic") for row in clean]
    profile = GoldUltraEngine(synthetic, clean).analyze_volume_profile_full()
    assert profile["poc"] is None
    assert profile["buy_pct"] == 50.0


def test_gold_engine_waits_on_malformed_market_data():
    clean = _bars()
    broken = [dict(row) for row in clean]
    broken[2]["close"] = float("nan")
    assert GoldUltraEngine(broken, clean).evaluate_gold()["signal"] == "WAIT"


def test_gold_engine_accepts_explicit_exchange_real_volume():
    clean = _bars()
    profile = GoldUltraEngine(clean, clean).analyze_volume_profile_full()
    assert profile["poc"] is not None
