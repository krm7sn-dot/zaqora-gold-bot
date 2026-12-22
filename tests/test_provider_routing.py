"""Regression tests for market-data provider coordinator routing."""
import datetime as dt
import importlib
import pytest


@pytest.fixture(autouse=True)
def _disable_admin_only_in_routing_tests(monkeypatch):
    monkeypatch.setenv("ADMIN_COMMANDS_ONLY", "0")
    for mod_name in ("gold_bot.gold_bot", "qawi_bot.signal_bot"):
        mod = importlib.import_module(mod_name)
        monkeypatch.setattr(mod, "ADMIN_COMMANDS_ONLY", False)


def _valid_candles(count, interval_seconds):
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(seconds=(count + 2) * interval_seconds)
    rows = []
    for index in range(count):
        stamp = start + dt.timedelta(seconds=index * interval_seconds)
        rows.append({
            "datetime": stamp.isoformat().replace("+00:00", "Z"),
            "open": "1.10000",
            "high": "1.10100",
            "low": "1.09900",
            "close": "1.10050",
            "volume": "100",
            "volume_source": "exchange_real",
        })
    return rows


def test_gold_candles_use_ctrader_primary_fallback_router(monkeypatch):
    module = importlib.import_module("gold_bot.gold_bot")
    calls = []
    expected = [{"close": 2600.0, "data_provider": "ctrader"}]

    def route(timeframe, outputsize, **kwargs):
        calls.append((timeframe, outputsize, kwargs))
        return expected

    monkeypatch.setattr(module, "fetch_preferred_gold_candles", route)
    candles = module.fetch_gold_candles("5min", 70)

    assert candles is expected
    assert len(calls) == 1
    assert calls[0][0:2] == ("5min", 70)
    assert calls[0][2]["environ"] is module._ENGINE_ENV
    assert calls[0][2]["admin_commands_only"] is False


def test_forex_h4_candles_use_shared_provider_coordinator(monkeypatch):
    module = importlib.import_module("qawi_bot.signal_bot")
    calls = []
    monkeypatch.setattr(module, "TD_KEY", "test-key")
    monkeypatch.setattr(module, "_H4_CACHE", {})
    monkeypatch.setattr(module, "request_json", lambda provider, request, *, timeout: (calls.append((provider, timeout, request.full_url)) or {"values": _valid_candles(20, 14400)}))
    candles = module._fetch_h4_candles("EUR/USD", 123.0)
    assert len(candles) == 20
    assert calls[0][0:2] == ("twelve_data", 8)
    assert "symbol=EUR%2FUSD" in calls[0][2]


def test_gold_price_comparison_uses_shared_provider_coordinator(monkeypatch):
    module = importlib.import_module("gold_bot.news_filter")
    calls = []
    monkeypatch.setattr(module, "_get_td_key", lambda: "test-key")
    monkeypatch.setattr(module, "_PRICE_SNAP_CACHE", {"ts": 0.0, "text": ""})
    monkeypatch.setattr(module, "request_json", lambda provider, request, *, timeout: (calls.append((provider, timeout, request.full_url)) or {"values": [{"close": "2050.0"}, {"close": "2040.0"}]}))
    result = module.get_gold_price_comparison()
    assert result
    assert calls[0][0:2] == ("twelve_data", 8)
    assert "symbol=XAU%2FUSD" in calls[0][2]



def test_forex_primary_candles_use_shared_provider_coordinator(monkeypatch):
    module = importlib.import_module("qawi_bot.signal_bot")
    calls = []
    candles = [
        {
            "datetime": f"2026-12-20 00:{i:02d}:00",
            "open": "1.1000",
            "high": "1.1010",
            "low": "1.0990",
            "close": "1.1005",
            "volume": "100",
        }
        for i in range(70)
    ]
    monkeypatch.setattr(module, "TD_KEY", "test-key")
    monkeypatch.setattr(module, "_CACHE", {})
    monkeypatch.setattr(
        module,
        "request_json",
        lambda provider, request, *, timeout: (
            calls.append((provider, timeout, request.full_url)) or {"values": candles}
        ),
    )
    monkeypatch.setattr(module, "check_candle_freshness", lambda *args: (True, ""))
    monkeypatch.setattr(module, "_fetch_h4_candles", lambda pair, now: candles[:20])
    monkeypatch.setattr(module.fn, "is_pair_in_news_danger", lambda *args: False)

    class _Analyzer:
        def __init__(self, *args, **kwargs):
            pass

        def evaluate_forex(self):
            return {"signal": "WAIT", "confidence": 0, "notes": []}

    monkeypatch.setattr(module, "ForexUltraEngine", _Analyzer)

    direction, _ = module.get_signal("EUR/USD", "5min")

    assert direction == "WAIT"
    assert len(calls) == 1
    assert calls[0][0:2] == ("twelve_data", 8)
    assert "symbol=EUR%2FUSD" in calls[0][2]


def test_gold_economic_calendar_uses_shared_provider_boundary(monkeypatch):
    module = importlib.import_module("gold_bot.news_filter")
    calls = []
    monkeypatch.setattr(
        module, "_CALENDAR_CACHE",
        {"ts": 0.0, "events": [], "available": False},
    )
    monkeypatch.setattr(
        module, "request_json_data",
        lambda provider, request, *, timeout: (
            calls.append((provider, timeout, request.full_url))
            or [{
                "country": "USD",
                "impact": "High",
                "title": "US CPI",
                "date": "2026-12-20T12:00:00Z",
            }]
        ),
    )
    events = module.fetch_usd_calendar(force_fresh=True)
    assert len(events) == 1
    assert calls[0][0:2] == ("economic_calendar", 8)


def test_forex_economic_calendar_uses_shared_provider_boundary(monkeypatch, tmp_path):
    module = importlib.import_module("qawi_bot.forex_news")
    calls = []
    monkeypatch.setattr(
        module, "_MEM",
        {"ts": 0.0, "events": None, "available": False, "retry_ts": 0.0},
    )
    monkeypatch.setattr(module, "CACHE_FILE", str(tmp_path / "calendar.json"))
    monkeypatch.setattr(
        module, "request_json_data",
        lambda provider, request, *, timeout: (
            calls.append((provider, timeout, request.full_url))
            or [{
                "country": "EUR",
                "impact": "High",
                "title": "ECB Rate Decision",
                "date": "2026-12-20T12:00:00Z",
            }]
        ),
    )
    events = module.fetch_forex_calendar(force_fresh=True)
    assert len(events) == 1
    assert calls[0][0:2] == ("economic_calendar", 8)


def test_gold_and_forex_news_radar_use_shared_byte_boundary(monkeypatch):
    xml = b"<rss><channel></channel></rss>"
    for module_name in ("gold_bot.news_radar", "qawi_bot.news_radar"):
        module = importlib.import_module(module_name)
        calls = []
        monkeypatch.setattr(module, "_CACHE", {"ts": 0.0, "headlines": []})
        monkeypatch.setattr(module, "FEEDS", ["https://news.invalid/rss"])
        monkeypatch.setattr(
            module, "request_bytes",
            lambda provider, request, *, timeout: (
                calls.append((provider, timeout, request.full_url)) or xml
            ),
        )
        assert module.get_live_market_news() == "لا توجد أخبار عاجلة استثنائية حالياً."
        assert calls[0][0:2] == ("market_news", 5)
