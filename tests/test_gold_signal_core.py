from gold_bot import signal_core


def test_signal_core_requires_all_five_timeframes():
    assert signal_core.analyze_gold_multi_candles({})["signal"] == "WAIT"


def test_signal_core_preserves_two_of_three_consensus(monkeypatch):
    monkeypatch.setattr(signal_core, "check_candle_freshness", lambda rows, tf: (True, "fresh"))

    class Engine:
        calls = 0
        def __init__(self, ltf, htf, **kwargs):
            assert kwargs == {"candles_are_closed": True}
        def evaluate_gold(self):
            Engine.calls += 1
            signal = "CALL" if Engine.calls <= 2 else "WAIT"
            return {"signal": signal, "confidence": 80, "notes": ["ok"]}

    monkeypatch.setattr(signal_core, "GoldUltraEngine", Engine)
    rows = [{"close": 1.0, "data_provider": "ctrader"}]
    data = {key: rows for key in ("5min", "15min", "1h", "4h", "1day")}
    result = signal_core.analyze_gold_multi_candles(data)
    assert result["signal"] == "CALL"
    assert result["frames"]["5m"]["signal"] == "CALL"


def test_signal_core_fails_closed_when_timeframe_providers_differ(monkeypatch):
    monkeypatch.setattr(signal_core, "check_candle_freshness", lambda rows, tf: (True, "fresh"))
    data = {
        key: [{"close": 1.0, "data_provider": ("twelve_data" if key == "1day" else "ctrader")}]
        for key in ("5min", "15min", "1h", "4h", "1day")
    }

    result = signal_core.analyze_gold_multi_candles(data)

    assert result["signal"] == "WAIT"
    assert result["reason"] == (
        f"{signal_core.DATA_PROVIDER_MISMATCH}: Timeframe data providers do not match."
    )

def test_analyze_gold_reports_provider_mismatch_for_all_analysis_paths(monkeypatch):
    from gold_bot import gold_bot as gold

    def make_candles():
        return [
            {"close": 2675.0, "data_provider": "ctrader"}
            for _ in range(70)
        ]

    monkeypatch.setattr(gold, "_admin_commands_only", lambda: False)
    monkeypatch.setattr(
        gold, "_gold_scalp_session_block_reason", lambda: None
    )
    monkeypatch.setattr(
        gold, "fetch_gold_candles",
        lambda interval, *args, **kwargs: make_candles(),
    )
    monkeypatch.setattr(
        gold, "get_htf_gold",
        lambda interval, now, **kwargs: make_candles(),
    )
    monkeypatch.setattr(
        gold, "check_candle_freshness",
        lambda *args, **kwargs: (True, "fresh"),
    )
    monkeypatch.setattr(
        gold, "same_candle_provider", lambda *frames: False
    )
    monkeypatch.setattr(
        gold, "_apply_gold_risk",
        lambda signal, report: (signal, report),
    )
    monkeypatch.setattr(
        gold, "check_gold_psych_level", lambda price: ""
    )

    for mode in ("5m", "scalp", "multi"):
        monkeypatch.setattr(gold, "_CACHE", {})
        monkeypatch.setattr(gold, "_HTF_CACHE", {})

        signal, report = gold.analyze_gold(mode)

        assert signal == "WAIT", f"{mode} did not fail closed"
        assert "DATA_PROVIDER_MISMATCH" in report, (
            f"{mode} did not expose the provider mismatch reason"
        )
