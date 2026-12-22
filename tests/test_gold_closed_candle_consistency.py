import numpy as np

from gold_bot.gold_ultra_engine import GoldUltraEngine
from gold_bot.market_data import same_candle_provider
from gold_bot.pro_analyzer import MegaMarketAnalyzer


def _bars(count, *, base=2600.0, provider="ctrader"):
    rows = []
    for index in range(count):
        opening = base + index * 0.2
        closing = opening + 0.1
        rows.append({
            "open": opening,
            "high": closing + 0.2,
            "low": opening - 0.2,
            "close": closing,
            "volume": 100.0 + index,
            "volume_source": "exchange_real",
            "data_provider": provider,
        })
    return rows


def test_gold_ultra_engine_uses_newest_closed_ltf_and_htf_bar_when_marked_closed():
    ltf = _bars(70)
    h4 = _bars(24, base=2500.0)

    legacy = GoldUltraEngine(ltf, h4)
    closed = GoldUltraEngine(ltf, h4, candles_are_closed=True)

    assert legacy.ltf["close"][-2] == ltf[-2]["close"]
    assert closed.ltf["close"][-2] == ltf[-1]["close"]
    assert closed.ltf["close"][-3] == ltf[-2]["close"]
    assert closed.h4["close"][-2] == h4[-1]["close"]
    assert closed.has_real_vol is True

    swing_lengths = []
    closed._swings = lambda data, left, right: (swing_lengths.append(len(data["high"])) or [], [])
    closed.analyze_macro_cycles_and_fib()
    assert swing_lengths == [len(h4)]


def test_mega_market_analyzer_uses_newest_closed_ltf_and_h4_bar_when_marked_closed():
    ltf = _bars(70)
    h4 = _bars(24, base=2500.0)

    legacy = MegaMarketAnalyzer(ltf, h4)
    closed = MegaMarketAnalyzer(ltf, h4, candles_are_closed=True)

    assert legacy.ltf["close"][-1] == ltf[-1]["close"]
    assert closed.ltf["close"][-1] == ltf[-1]["close"]
    assert closed.ltf["close"][-2] == ltf[-2]["close"]
    assert closed.h4["close"][-1] == h4[-1]["close"]
    assert closed.h4["close"][-2] == h4[-2]["close"]
    assert np.isfinite(closed.ltf["close"][-1])


def test_same_candle_provider_accepts_uniform_source_across_all_frames():
    frames = [
        _bars(8, provider="ctrader"),
        _bars(12, provider="CTRADER"),
        _bars(20, provider="ctrader"),
    ]

    assert same_candle_provider(*frames) is True


def test_same_candle_provider_rejects_different_or_missing_frame_sources():
    ctrader = _bars(8, provider="ctrader")
    twelve_data = _bars(8, provider="twelve_data")
    mixed_inside_frame = _bars(8, provider="ctrader")
    mixed_inside_frame[-1]["data_provider"] = "twelve_data"
    missing_source = _bars(8)
    del missing_source[2]["data_provider"]

    assert same_candle_provider(ctrader, twelve_data) is False
    assert same_candle_provider(ctrader, mixed_inside_frame) is False
    assert same_candle_provider(ctrader, missing_source) is False
    assert same_candle_provider(ctrader, []) is False


def test_mega_market_analyzer_uses_latest_closed_h4_close_for_confirmation(monkeypatch):
    ltf = _bars(70)
    h4 = _bars(24, base=2500.0)
    h4[-1]["open"] = 2700.0
    h4[-1]["close"] = 2705.0
    h4[-1]["high"] = 2710.0
    h4[-1]["low"] = 2695.0

    analyzer = MegaMarketAnalyzer(ltf, h4, candles_are_closed=True)
    monkeypatch.setattr(
        analyzer, "_get_swings",
        lambda data, left, right: ([(3, 2700.0)], [(4, 2400.0)]),
    )

    bias, _ = analyzer.analyze_h4_trend()

    assert bias == "BULLISH"
