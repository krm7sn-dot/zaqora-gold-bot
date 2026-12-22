"""Deterministic, descriptive trading-methodology context.

The five research lenses never vote, generate entries, or alter strategy/risk.
Volume-based statements require explicitly identified real provider volume.
"""
from __future__ import annotations

import math
from typing import Any

_REAL_VOLUME_SOURCES = {"real", "provider_real", "exchange_real", "tick_real"}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _closed_rows(candles: Any) -> list[dict]:
    if not isinstance(candles, (list, tuple)):
        return []
    rows = []
    for item in candles:
        if not isinstance(item, dict):
            continue
        row = {key: _number(item.get(key)) for key in ("open", "high", "low", "close")}
        if any(value is None for value in row.values()):
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]):
            continue
        if row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        source = str(item.get("volume_source") or "").strip().lower()
        volume = _number(item.get("volume"))
        if source in _REAL_VOLUME_SOURCES and volume is not None and volume > 0:
            row["volume"] = volume
            row["volume_source"] = source
        rows.append(row)
    # The final provider candle may still be forming.
    return rows[:-1] if len(rows) >= 3 else rows


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _pivots(rows: list[dict], left: int = 2, right: int = 2):
    highs, lows = [], []
    for i in range(left, len(rows) - right):
        high, low = rows[i]["high"], rows[i]["low"]
        if high > max(row["high"] for row in rows[i-left:i]) and high >= max(
            row["high"] for row in rows[i+1:i+right+1]
        ):
            highs.append((i, high))
        if low < min(row["low"] for row in rows[i-left:i]) and low <= min(
            row["low"] for row in rows[i+1:i+right+1]
        ):
            lows.append((i, low))
    return highs, lows


def _price_action(rows: list[dict]) -> str:
    if len(rows) < 3:
        return "بيانات غير كافية لقراءة حركة السعر."
    prev, last = rows[-2], rows[-1]
    span = max(last["high"] - last["low"], 1e-12)
    body = abs(last["close"] - last["open"])
    upper = last["high"] - max(last["open"], last["close"])
    lower = min(last["open"], last["close"]) - last["low"]
    if last["close"] > prev["high"] and last["close"] > last["open"]:
        return "إغلاق صاعد فوق قمة الشمعة السابقة؛ يلزم ثبات/إعادة اختبار."
    if last["close"] < prev["low"] and last["close"] < last["open"]:
        return "إغلاق هابط تحت قاع الشمعة السابقة؛ يلزم ثبات/إعادة اختبار."
    if lower / span >= 0.45 and last["close"] >= last["open"]:
        return "رفض سعري من الأسفل؛ لا يؤكد الانعكاس منفرداً."
    if upper / span >= 0.45 and last["close"] <= last["open"]:
        return "رفض سعري من الأعلى؛ لا يؤكد الانعكاس منفرداً."
    if body / span <= 0.12:
        return "شمعة تردد؛ لا يوجد حسم سعري."
    return "لا يظهر كسر أو نموذج شموع قوي ضمن القواعد المحدودة."


def _ict_smc(rows: list[dict]) -> str:
    if len(rows) < 15:
        return "بيانات غير كافية لتقييم BOS/CHOCH والسيولة."
    swing_highs, swing_lows = _pivots(rows)
    if not swing_highs or not swing_lows:
        return "لا توجد قمم/قيعان مؤكدة كافية لبنية ICT/SMC."
    last = rows[-1]
    high_idx, high = swing_highs[-1]
    low_idx, low = swing_lows[-1]
    previous_highs = [item for item in swing_highs if item[0] < high_idx]
    previous_lows = [item for item in swing_lows if item[0] < low_idx]
    trend = "mixed"
    if previous_highs and previous_lows:
        if high > previous_highs[-1][1] and low > previous_lows[-1][1]:
            trend = "bullish"
        elif high < previous_highs[-1][1] and low < previous_lows[-1][1]:
            trend = "bearish"
    tags = []
    if last["high"] > high and last["close"] < high:
        tags.append("سحب سيولة أعلى القمة المؤكدة ثم إغلاق دونها")
    elif last["low"] < low and last["close"] > low:
        tags.append("سحب سيولة أسفل القاع المؤكد ثم إغلاق فوقه")
    if last["close"] > high:
        tags.append("BOS صاعد فوق آخر قمة مؤكدة")
        if trend == "bearish":
            tags.append("احتمال CHOCH صاعد مقابل البنية السابقة")
        opposite = [row for row in rows[-7:-1] if row["close"] < row["open"]]
        if opposite:
            block = opposite[-1]
            tags.append(
                f"منطقة Bullish Order Block مرشحة {block['low']:.6g}-{block['high']:.6g}"
            )
    elif last["close"] < low:
        tags.append("BOS هابط تحت آخر قاع مؤكد")
        if trend == "bullish":
            tags.append("احتمال CHOCH هابط مقابل البنية السابقة")
        opposite = [row for row in rows[-7:-1] if row["close"] > row["open"]]
        if opposite:
            block = opposite[-1]
            tags.append(
                f"منطقة Bearish Order Block مرشحة {block['low']:.6g}-{block['high']:.6g}"
            )
    first, third = rows[-3], rows[-1]
    if third["low"] > first["high"]:
        tags.append("فجوة قيمة عادلة صاعدة FVG مرشحة")
    elif third["high"] < first["low"]:
        tags.append("فجوة قيمة عادلة هابطة FVG مرشحة")
    if tags:
        return "؛ ".join(tags[:3]) + ". المناطق/النماذج مرشحة وتحتاج تحققاً، وليست أوامر دخول."
    return "لا يظهر BOS/CHOCH أو سحب سيولة أو FVG واضح في آخر نافذة مؤكدة."


def _wyckoff(rows: list[dict]) -> str:
    if len(rows) < 20:
        return "بيانات غير كافية لتقييم نطاق وايكوف."
    window = rows[-20:]
    prior, last = window[:-1], window[-1]
    top = max(row["high"] for row in prior)
    bottom = min(row["low"] for row in prior)
    if top <= bottom:
        return "نطاق وايكوف غير صالح."
    if last["low"] < bottom and last["close"] > bottom:
        setup = "احتمال Spring (كسر القاع والعودة داخل النطاق)"
    elif last["high"] > top and last["close"] < top:
        setup = "احتمال Upthrust (اختراق القمة والعودة داخل النطاق)"
    else:
        pos = (last["close"] - bottom) / (top - bottom)
        setup = (
            "السعر قرب أعلى النطاق؛ قد يمثل قوة أو مقاومة." if pos >= 0.8 else
            "السعر قرب أدنى النطاق؛ قد يمثل ضعفاً أو دعماً." if pos <= 0.2 else
            "السعر في وسط النطاق؛ لا يوجد حسم تجميع/تصريف."
        )
    real_volume = all(
        "volume" in row and row.get("volume_source") in _REAL_VOLUME_SOURCES
        for row in window
    )
    if real_volume:
        avg = sum(row["volume"] for row in prior) / len(prior)
        volume_note = (
            "الحجم الحقيقي أعلى من متوسط النطاق." if avg > 0 and last["volume"] >= avg * 1.5
            else "الحجم الحقيقي لا يقدم تأكيداً استثنائياً."
        )
    else:
        volume_note = "الحجم الحقيقي غير متاح/غير موثق؛ لا يمكن تأكيد الحجم."
    return setup + " " + volume_note


def _trend_momentum(rows: list[dict]) -> str:
    closes = [row["close"] for row in rows]
    if len(closes) < 20:
        return "أقل من 20 شمعة مغلقة؛ قراءة الاتجاه والزخم محدودة."
    fast = _ema(closes[-20:], 20)
    slow = _ema(closes[-min(50, len(closes)):], min(50, len(closes)))
    changes = [b - a for a, b in zip(closes[-15:-1], closes[-14:])]
    gains = sum(max(x, 0.0) for x in changes) / max(len(changes), 1)
    losses = sum(max(-x, 0.0) for x in changes) / max(len(changes), 1)
    rsi = 100.0 if losses == 0 and gains > 0 else (
        50.0 if losses == 0 else 100.0 - 100.0 / (1.0 + gains / losses)
    )
    direction = (
        "اتساق اتجاهي صاعد" if closes[-1] > fast > slow else
        "اتساق اتجاهي هابط" if closes[-1] < fast < slow else
        "المتوسطات غير متوافقة؛ الاتجاه مختلط"
    )
    momentum = "زخم مرتفع" if rsi >= 70 else "زخم منخفض" if rsi <= 30 else "زخم متوسط"
    return f"{direction}؛ RSI تقريبي {rsi:.1f} ({momentum})."


def _volume_profile(rows: list[dict]) -> str:
    window = rows[-60:]
    if len(window) < 20:
        return "بيانات غير كافية لبناء Volume Profile."
    if not all(
        "volume" in row and row.get("volume_source") in _REAL_VOLUME_SOURCES
        for row in window
    ):
        return "غير متاح: لا توجد أحجام حقيقية موثقة لكل الشموع المطلوبة؛ لن يُستخدم حجم اصطناعي."
    low, high = min(row["low"] for row in window), max(row["high"] for row in window)
    if high <= low:
        return "غير متاح: النطاق السعري غير صالح."
    bins, weights = 24, [0.0] * 24
    for row in window:
        index = min(bins - 1, int((row["close"] - low) / (high - low) * bins))
        weights[max(0, index)] += row["volume"]
    total = sum(weights)
    if total <= 0:
        return "غير متاح: مجموع الحجم الحقيقي يساوي صفراً."
    poc_index = max(range(bins), key=lambda i: weights[i])
    selected, accumulated = {poc_index}, weights[poc_index]
    left = right = poc_index
    while accumulated < total * 0.70 and (left > 0 or right < bins - 1):
        next_left = weights[left - 1] if left > 0 else -1.0
        next_right = weights[right + 1] if right < bins - 1 else -1.0
        if next_right > next_left and right < bins - 1:
            right += 1
            accumulated += weights[right]
            selected.add(right)
        elif left > 0:
            left -= 1
            accumulated += weights[left]
            selected.add(left)
        else:
            break
    step = (high - low) / bins
    poc = low + (poc_index + 0.5) * step
    val = low + min(selected) * step
    vah = low + (max(selected) + 1) * step
    return f"POC={poc:.6g}؛ نطاق القيمة التقريبي 70%: VAL={val:.6g} إلى VAH={vah:.6g} (حجم حقيقي موثق)."


def build_methodology_context(ltf_candles: Any, htf_candles: Any) -> dict:
    """Return five bounded, evidence-only analysis lenses."""
    ltf, htf = _closed_rows(ltf_candles), _closed_rows(htf_candles)
    if len(ltf) < 3 or len(htf) < 3:
        return {
            "status": "insufficient_data",
            "disclaimer": "قراءة تعليمية وصفية فقط؛ لا تغيّر CALL/PUT/WAIT أو إدارة المخاطر.",
            "methods": {},
        }
    return {
        "status": "descriptive",
        "disclaimer": "مدارس مستقلة قد تختلف؛ قراءة وصفية لا تغيّر CALL/PUT/WAIT، وليست تصويتاً أو توصية دخول ولا تغيّر إدارة المخاطر.",
        "methods": {
            "price_action": _price_action(ltf),
            "ict_smc": _ict_smc(ltf),
            "wyckoff": _wyckoff(htf),
            "trend_momentum": _trend_momentum(htf),
            "volume_profile": _volume_profile(ltf),
        },
    }
