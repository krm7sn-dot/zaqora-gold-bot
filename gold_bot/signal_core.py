"""Pure Gold multi-timeframe technical analysis.

This module deliberately has no Telegram, persistence, database, provider, or
background-task imports. Callers supply already-fetched candle snapshots.
"""
from __future__ import annotations

from gold_bot.gold_ultra_engine import GoldUltraEngine
from gold_bot.market_data import DATA_PROVIDER_MISMATCH, same_candle_provider
from gold_bot.risk_engine import check_candle_freshness


def analyze_gold_multi_candles(candles: dict[str, list[dict]]) -> dict:
    """Evaluate the existing 5m/15m/1h engines against H4/D1 confirmations."""
    required = {"5min", "15min", "1h", "4h", "1day"}
    if not isinstance(candles, dict) or not required.issubset(candles):
        return {"signal": "WAIT", "reason": "Missing required timeframe data.", "frames": {}}

    for timeframe in ("5min", "15min", "1h", "4h", "1day"):
        rows = candles.get(timeframe)
        if not isinstance(rows, list) or not rows:
            return {"signal": "WAIT", "reason": f"{timeframe} data is unavailable.", "frames": {}}
        fresh, reason = check_candle_freshness(rows, timeframe)
        if not fresh:
            return {"signal": "WAIT", "reason": f"{timeframe}: {reason}", "frames": {}}

    if not same_candle_provider(
        *(candles[timeframe] for timeframe in ("5min", "15min", "1h", "4h", "1day"))
    ):
        return {"signal": "WAIT", "reason": f"{DATA_PROVIDER_MISMATCH}: Timeframe data providers do not match.", "frames": {}}

    try:
        e5 = GoldUltraEngine(candles["5min"], candles["4h"], candles_are_closed=True).evaluate_gold()
        e15 = GoldUltraEngine(candles["15min"], candles["4h"], candles_are_closed=True).evaluate_gold()
        e1h = GoldUltraEngine(candles["1h"], candles["1day"], candles_are_closed=True).evaluate_gold()
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):
        return {"signal": "WAIT", "reason": "Technical engine rejected candle data.", "frames": {}}

    signals = [e5.get("signal"), e15.get("signal"), e1h.get("signal")]
    if signals.count("CALL") >= 2 and "PUT" not in signals:
        signal = "CALL"
    elif signals.count("PUT") >= 2 and "CALL" not in signals:
        signal = "PUT"
    else:
        signal = "WAIT"

    return {
        "signal": signal,
        "reason": "Multi-timeframe technical consensus.",
        "frames": {
            "5m": {"signal": e5.get("signal", "WAIT"), "confidence": e5.get("confidence", 0)},
            "15m": {"signal": e15.get("signal", "WAIT"), "confidence": e15.get("confidence", 0)},
            "1h": {"signal": e1h.get("signal", "WAIT"), "confidence": e1h.get("confidence", 0)},
        },
        "price": float(candles["5min"][-1]["close"]),
        "notes": list(e1h.get("notes") or [])[:5],
    }
