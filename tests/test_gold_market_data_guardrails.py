"""Gold-only market-data guardrails migrated from the retired diagnostics CLI tests."""
import urllib.error
import urllib.request

import pytest


def test_gold_twelve_data_fallback_requires_key_before_provider_call(monkeypatch):
    from gold_bot import market_data_provider

    calls = []
    monkeypatch.setattr(
        market_data_provider,
        "request_json",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    with pytest.raises(ValueError, match="key is not configured"):
        market_data_provider._fetch_twelve_data("5min", 70, environ={})

    assert calls == []


def test_gold_calendar_http_429_without_cached_calendar_fails_closed(monkeypatch):
    from gold_bot import news_filter

    monkeypatch.setattr(
        news_filter,
        "_CALENDAR_CACHE",
        {"ts": 0.0, "events": [], "available": False},
    )

    def rate_limited(*args, **kwargs):
        raise urllib.error.HTTPError(
            "https://calendar.invalid/feed?token=private-value",
            429,
            "Too Many Requests",
            hdrs=None,
            fp=None,
        )

    monkeypatch.setattr(news_filter, "request_json_data", rate_limited)

    assert news_filter.fetch_usd_calendar(force_fresh=True) == []
    status = news_filter.check_gold_news_status()

    assert status["available"] is False
    assert status["danger"] is True
    assert "تعذر التحقق من التقويم الاقتصادي" in status["message"]


def test_gold_provider_response_limit_does_not_expose_request_url(monkeypatch):
    from gold_bot.provider import (
        ProviderCoordinator,
        ProviderResponseTooLargeError,
    )

    class OversizedResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            return b"x" * size

    secret_url = "https://provider.invalid/feed?apikey=private-value"
    request = urllib.request.Request(secret_url)
    coordinator = ProviderCoordinator(
        min_interval=0,
        dedupe_ttl=0,
        max_response_bytes=8,
        max_cache_bytes=8,
    )
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: OversizedResponse(),
    )

    with pytest.raises(ProviderResponseTooLargeError) as error:
        coordinator.request_bytes("market_news", request, timeout=1)

    assert secret_url not in str(error.value)
    assert "provider.invalid" not in str(error.value)
    assert "private-value" not in str(error.value)


def test_gold_diagnostic_get_scope_allows_only_exact_https_readonly_endpoints():
    from gold_bot.provider import (
        _diagnostic_get_allowed,
        diagnostic_readonly_get_scope,
    )

    allowed = [
        ("twelve_data", "https://api.twelvedata.com/time_series?symbol=XAU%2FUSD"),
        ("economic_calendar", "https://nfs.faireconomy.media/ff_calendar_thisweek.json"),
        ("market_news", "https://news.google.com/rss/search?q=XAU%2FUSD"),
    ]
    denied = [
        ("twelve_data", "http://api.twelvedata.com/time_series"),
        ("twelve_data", "https://api.twelvedata.com/other"),
        ("market_news", "https://news.google.com/other"),
        ("market_news", "https://evil.example/rss/search"),
        ("economic_calendar", "https://nfs.faireconomy.media.evil.example/ff_calendar_thisweek.json"),
        ("market_news", "https://user:pass@news.google.com/rss/search"),
    ]

    with diagnostic_readonly_get_scope():
        for provider, url in allowed:
            assert _diagnostic_get_allowed(provider, urllib.request.Request(url))
        for provider, url in denied:
            assert not _diagnostic_get_allowed(provider, urllib.request.Request(url))

        post = urllib.request.Request(
            "https://api.twelvedata.com/time_series",
            data=b"unexpected",
            method="POST",
        )
        assert not _diagnostic_get_allowed("twelve_data", post)
        assert not _diagnostic_get_allowed(
            "gemini",
            urllib.request.Request("https://generativelanguage.googleapis.com/"),
        )

    assert not _diagnostic_get_allowed(
        "twelve_data",
        urllib.request.Request(allowed[0][1]),
    )
