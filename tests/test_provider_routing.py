"""Regression tests for Gold provider coordinator routing."""
import importlib

from gold_bot.config import current_engine_environment, engine_environment_scope


def test_gold_candles_use_ctrader_primary_fallback_router(monkeypatch):
    module = importlib.import_module("gold_bot.gold_bot")
    calls = []
    expected = [{"close": 2600.0, "data_provider": "ctrader"}]

    def route(timeframe, outputsize, **kwargs):
        calls.append((timeframe, outputsize, kwargs))
        return expected

    monkeypatch.setattr(module, "fetch_preferred_gold_candles", route)
    with engine_environment_scope({
        "ADMIN_COMMANDS_ONLY": "0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        active_environment = current_engine_environment("gold")
        candles = module.fetch_gold_candles("5min", 70)

    assert candles is expected
    assert len(calls) == 1
    assert calls[0][0:2] == ("5min", 70)
    assert calls[0][2]["environ"] is active_environment
    assert calls[0][2]["admin_commands_only"] is False


def test_gold_price_comparison_uses_shared_provider_coordinator(monkeypatch):
    module = importlib.import_module("gold_bot.news_filter")
    calls = []
    monkeypatch.setattr(module, "_get_td_key", lambda: "test-key")
    monkeypatch.setattr(module, "_PRICE_SNAP_CACHE", {"ts": 0.0, "text": ""})
    monkeypatch.setattr(
        module,
        "request_json",
        lambda provider, request, *, timeout: (
            calls.append((provider, timeout, request.full_url))
            or {"values": [{"close": "2050.0"}, {"close": "2040.0"}]}
        ),
    )
    result = module.get_gold_price_comparison()
    assert result
    assert calls[0][0:2] == ("twelve_data", 8)
    assert "symbol=XAU%2FUSD" in calls[0][2]


def test_gold_economic_calendar_uses_shared_provider_boundary(monkeypatch):
    module = importlib.import_module("gold_bot.news_filter")
    calls = []
    monkeypatch.setattr(
        module,
        "_CALENDAR_CACHE",
        {"ts": 0.0, "events": [], "available": False},
    )
    monkeypatch.setattr(
        module,
        "request_json_data",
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


def test_gold_news_radar_uses_shared_byte_boundary(monkeypatch):
    module = importlib.import_module("gold_bot.news_radar")
    calls = []
    xml = b"<rss><channel></channel></rss>"

    monkeypatch.setattr(module, "_CACHE", {"ts": 0.0, "headlines": []})
    monkeypatch.setattr(module, "FEEDS", ["https://news.invalid/rss"])
    monkeypatch.setattr(
        module,
        "request_bytes",
        lambda provider, request, *, timeout: (
            calls.append((provider, timeout, request.full_url)) or xml
        ),
    )

    assert module.get_live_market_news() == "لا توجد أخبار عاجلة استثنائية حالياً."
    assert calls[0][0:2] == ("market_news", 5)
