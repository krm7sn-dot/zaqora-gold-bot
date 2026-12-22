from gold_bot import signal_core


def test_signal_core_requires_all_five_timeframes():
    assert signal_core.analyze_gold_multi_candles({})["signal"] == "WAIT"


def test_signal_core_preserves_two_of_three_consensus(monkeypatch):
    monkeypatch.setattr(signal_core, "check_candle_freshness", lambda rows, tf: (True, "fresh"))

    class Engine:
        calls = 0
        def __init__(self, ltf, htf):
            pass
        def evaluate_gold(self):
            Engine.calls += 1
            signal = "CALL" if Engine.calls <= 2 else "WAIT"
            return {"signal": signal, "confidence": 80, "notes": ["ok"]}

    monkeypatch.setattr(signal_core, "GoldUltraEngine", Engine)
    rows = [{"close": 1.0}]
    data = {key: rows for key in ("5min", "15min", "1h", "4h", "1day")}
    result = signal_core.analyze_gold_multi_candles(data)
    assert result["signal"] == "CALL"
    assert result["frames"]["5m"]["signal"] == "CALL"
