from datetime import datetime, timezone
import numpy as np

class MegaMarketAnalyzer:
    def __init__(
        self,
        candles_ltf: list,
        candles_h4: list,
        *,
        candles_are_closed: bool = False,
    ):
        """
        candles_ltf / candles_h4: قائمة قواميس (List of Dicts) كل عنصر يحتوي على:
        {'open': float, 'high': float, 'low': float, 'close': float, 'volume': float, 'volume_source': 'real' (للبيانات الموثقة فقط)}
        """
        self.ltf_has_real_vol = self._has_complete_real_volume(candles_ltf)
        self.h4_has_real_vol = self._has_complete_real_volume(candles_h4)
        self.ltf = self._prepare_arrays(candles_ltf)
        self.h4 = self._prepare_arrays(candles_h4)
        if candles_are_closed:
            self.ltf = self._append_closed_bar_sentinel(self.ltf)
            self.h4 = self._append_closed_bar_sentinel(self.h4)

    @staticmethod
    def _append_closed_bar_sentinel(arrays):
        """Make the newest closed bar occupy the legacy current-bar index."""
        if not len(arrays.get("close", ())):
            return arrays
        return {key: np.append(values, values[-1]) for key, values in arrays.items()}

    def _has_complete_real_volume(self, candles):
        if hasattr(candles, "to_dict"):
            candles = candles.to_dict("records")
        if not isinstance(candles, (list, tuple)) or not candles:
            return False

        real_volume_sources = {"real", "provider_real", "exchange_real", "tick_real"}
        try:
            for item in candles:
                if not isinstance(item, dict) or "volume" not in item:
                    return False
                if item["volume"] is None:
                    return False
                value = float(item["volume"])
                source = str(item.get("volume_source") or "").strip().lower()
                if not np.isfinite(value) or value <= 0 or source not in real_volume_sources:
                    return False
            return True
        except (TypeError, ValueError, OverflowError):
            return False

    def _prepare_arrays(self, candles):
        if hasattr(candles, "to_dict"):
            candles = candles.to_dict("records")
        if not isinstance(candles, (list, tuple)) or not candles:
            raise ValueError("candles must be a non-empty list")
        rows = []
        for item in candles:
            if not isinstance(item, dict):
                raise ValueError("each candle must be a dictionary")
            try:
                row = [float(item[k]) for k in ("open", "high", "low", "close")]
                volume = float(item.get("volume", 0) or 0)
            except (KeyError, TypeError, ValueError, OverflowError):
                raise ValueError("invalid candle OHLCV values") from None
            if not np.all(np.isfinite(row)) or not np.isfinite(volume):
                raise ValueError("candle values must be finite")
            opening, high, low, close = row
            if high < max(opening, close, low) or low > min(opening, close, high):
                raise ValueError("inconsistent candle high/low")
            if volume < 0:
                raise ValueError("volume cannot be negative")
            rows.append((*row, volume))
        data = np.asarray(rows, dtype=float)
        o, h, l, c, v = data.T
        return {"open": o, "high": h, "low": l, "close": c, "volume": v}

    def _ema(self, arr, span):
        alpha = 2.0 / (span + 1.0)
        ema = np.zeros_like(arr)
        ema[0] = arr[0]
        for i in range(1, len(arr)):
            ema[i] = alpha * arr[i] + (1.0 - alpha) * ema[i - 1]
        return ema

    def _get_swings(self, data, left=3, right=3):
        highs = data['high']
        lows = data['low']
        swing_highs = []
        swing_lows = []
        for i in range(left, len(highs) - right):
            if highs[i] == np.max(highs[i - left : i + right + 1]):
                swing_highs.append((i, highs[i]))
            if lows[i] == np.min(lows[i - left : i + right + 1]):
                swing_lows.append((i, lows[i]))
        return swing_highs, swing_lows

    def analyze_h4_trend(self):
        highs, lows = self._get_swings(self.h4, left=3, right=2)
        if not highs or not lows:
            return "NEUTRAL", "بيانات H4 غير كافية لتحديد القمم والقيعان"

        last_swing_high = highs[-1][1]
        last_swing_low = lows[-1][1]
        idx = -2 if len(self.h4['close']) >= 2 else -1
        close_price = self.h4['close'][idx]

        if close_price < last_swing_low:
            return "BEARISH", f"إغلاق H4 ({close_price:.5g}) تحت آخر قاع ({last_swing_low:.5g})"
        elif close_price > last_swing_high:
            return "BULLISH", f"إغلاق H4 ({close_price:.5g}) فوق آخر قمة ({last_swing_high:.5g})"
        else:
            ema20_h4 = self._ema(self.h4['close'], 20)[idx]
            if close_price > ema20_h4:
                return "BULLISH_WEAK", "السعر داخل نطاق H4 لكن أعلى متوسط 20"
            return "BEARISH_WEAK", "السعر داخل نطاق H4 لكن أدنى متوسط 20"

    def analyze_volume_profile_and_delta(self, lookback=60, bins=24):
        c = self.ltf['close'][-lookback:]
        h = self.ltf['high'][-lookback:]
        l = self.ltf['low'][-lookback:]
        v = self.ltf['volume'][-lookback:]

        if not self.ltf_has_real_vol:
            return {
                "poc": None,
                "position": "UNAVAILABLE",
                "delta_bias": "NEUTRAL",
                "buy_pct": 50.0,
                "volume_source": "ESTIMATED_OR_INCOMPLETE",
            }

        price_min = np.min(l)
        price_max = np.max(h)
        if price_max == price_min:
            return {
                "poc": price_max,
                "position": "AT_POC",
                "delta_bias": "NEUTRAL",
                "buy_pct": 50.0,
                "volume_source": "REAL" if self.ltf_has_real_vol else "ESTIMATED_OR_INCOMPLETE",
            }

        hist, bin_edges = np.histogram(c, bins=bins, range=(price_min, price_max), weights=v)
        poc_idx = int(np.argmax(hist))
        poc_price = (bin_edges[poc_idx] + bin_edges[poc_idx + 1]) / 2.0

        current_close = self.ltf['close'][-1]
        if current_close > poc_price * 1.0002:
            pos = "ABOVE_POC"
        elif current_close < poc_price * 0.9998:
            pos = "BELOW_POC"
        else:
            pos = "AT_POC"

        if not self.ltf_has_real_vol:
            return {
                "poc": poc_price,
                "position": pos,
                "delta_bias": "NEUTRAL",
                "buy_pct": 50.0,
                "volume_source": "ESTIMATED_OR_INCOMPLETE",
            }

        # زخم الشراء مقابل البيع لآخر 10 شموع
        c10 = self.ltf['close'][-10:]
        h10 = self.ltf['high'][-10:]
        l10 = self.ltf['low'][-10:]
        v10 = self.ltf['volume'][-10:]

        ranges = np.maximum(h10 - l10, 1e-9)
        buy_ratios = (c10 - l10) / ranges
        buy_vol = np.sum(v10 * buy_ratios)
        sell_vol = np.sum(v10 * (1.0 - buy_ratios))
        total_vol = max(buy_vol + sell_vol, 1e-9)
        buy_dominance = buy_vol / total_vol

        if buy_dominance >= 0.58:
            delta_bias = "BUY_MOMENTUM"
        elif buy_dominance <= 0.42:
            delta_bias = "SELL_MOMENTUM"
        else:
            delta_bias = "NEUTRAL"

        return {
            "poc": poc_price,
            "position": pos,
            "delta_bias": delta_bias,
            "buy_pct": round(float(buy_dominance) * 100, 1),
            "volume_source": "REAL"
        }

    def analyze_smc_ict(self):
        sub_data = {k: v[:-1] for k, v in self.ltf.items()}
        highs, lows = self._get_swings(sub_data, left=2, right=2)

        o, h, l, c = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close']
        results = {"sweep": "NONE", "structure": "NONE", "fvg": "NONE", "order_block": "NONE"}

        # أ) سحب السيولة
        if highs:
            prev_high = highs[-1][1]
            if h[-2] > prev_high and c[-2] < prev_high:
                results["sweep"] = "BEARISH_SWEEP"
        if lows:
            prev_low = lows[-1][1]
            if l[-2] < prev_low and c[-2] > prev_low:
                results["sweep"] = "BULLISH_SWEEP"

        # ب) كسر الهيكل BOS / CHoCH
        if len(highs) >= 2 and len(lows) >= 2:
            last_h, prev_h = highs[-1][1], highs[-2][1]
            last_l, prev_l = lows[-1][1], lows[-2][1]
            if c[-2] > last_h:
                results["structure"] = "CHOCH_BULLISH" if last_h < prev_h else "BOS_BULLISH"
            elif c[-2] < last_l:
                results["structure"] = "CHOCH_BEARISH" if last_l > prev_l else "BOS_BEARISH"

        # ج) FVG
        if l[-2] > h[-4] and c[-3] > o[-3]:
            results["fvg"] = "BULLISH_FVG"
        elif h[-2] < l[-4] and c[-3] < o[-3]:
            results["fvg"] = "BEARISH_FVG"

        # د) Order Block
        body_c1 = abs(c[-2] - o[-2])
        body_c2 = abs(c[-3] - o[-3])
        if c[-3] < o[-3] and c[-2] > o[-2] and body_c1 > body_c2 * 1.5 and c[-2] > h[-3]:
            results["order_block"] = "BULLISH_OB"
        elif c[-3] > o[-3] and c[-2] < o[-2] and body_c1 > body_c2 * 1.5 and c[-2] < l[-3]:
            results["order_block"] = "BEARISH_OB"

        return results

    def analyze_classic_and_pa(self):
        o, h, l, c = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close']
        ema9 = self._ema(c, 9)
        ema21 = self._ema(c, 21)

        # RSI 14
        deltas = np.diff(c)
        gains = np.where(deltas > 0, deltas, 0.0)
        losses = np.where(deltas < 0, -deltas, 0.0)
        avg_gain = np.mean(gains[-14:]) if len(gains) >= 14 else 0.0
        avg_loss = np.mean(losses[-14:]) if len(losses) >= 14 else 0.0
        rsi14 = 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss))) if avg_loss > 0 else 50.0

        # ATR 14 & ADX 14
        tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
        atr14 = np.mean(tr[-14:]) if len(tr) >= 14 else (h[-2] - l[-2])

        up_move = h[1:] - h[:-1]
        down_move = l[:-1] - l[1:]
        plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
        minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

        n = len(tr)
        if n >= 28:
            dx_list = []
            for k in range(n - 14, n):
                atr_k = np.mean(tr[k - 14 : k])
                if atr_k > 0:
                    pdi = 100.0 * np.mean(plus_dm[k - 14 : k]) / atr_k
                    mdi = 100.0 * np.mean(minus_dm[k - 14 : k]) / atr_k
                    if (pdi + mdi) > 0:
                        dx_list.append(abs(pdi - mdi) / (pdi + mdi) * 100.0)
            adx14 = float(np.mean(dx_list)) if dx_list else 25.0
        else:
            adx14 = 25.0

        total_range = max(h[-2] - l[-2], 1e-9)
        body_size = abs(c[-2] - o[-2])
        body_ratio = body_size / total_range
        extension_ratio = total_range / max(atr14, 1e-9)

        pa_pattern = "NONE"
        if c[-2] > o[-2] and c[-3] < o[-3] and c[-2] >= o[-3] and o[-2] <= c[-3]:
            pa_pattern = "BULLISH_ENGULFING"
        elif c[-2] < o[-2] and c[-3] > o[-3] and c[-2] <= o[-3] and o[-2] >= c[-3]:
            pa_pattern = "BEARISH_ENGULFING"

        res_level = np.max(h[-52:-2]) if len(h) >= 52 else np.max(h[:-2])
        sup_level = np.min(l[-52:-2]) if len(l) >= 52 else np.min(l[:-2])
        near_resistance = abs(c[-2] - res_level) <= (atr14 * 0.4)
        near_support = abs(c[-2] - sup_level) <= (atr14 * 0.4)

        # فلتر تأكيد سحب السيولة عند أقصى صعود أو أدنى نزول
        recent_high = np.max(h[-4:-1])
        recent_low = np.min(l[-4:-1])
        upper_wick_c = h[-2] - max(o[-2], c[-2])
        lower_wick_c = min(o[-2], c[-2]) - l[-2]
        swept_high_unconfirmed = (recent_high >= res_level and c[-2] >= res_level)
        swept_low_unconfirmed = (recent_low <= sup_level and c[-2] <= sup_level)
        confirmed_top_reversal = (recent_high >= res_level and c[-2] < res_level and c[-2] < o[-2] and (upper_wick_c / total_range >= 0.35 or pa_pattern == "BEARISH_ENGULFING"))
        confirmed_bottom_reversal = (recent_low <= sup_level and c[-2] > sup_level and c[-2] > o[-2] and (lower_wick_c / total_range >= 0.35 or pa_pattern == "BULLISH_ENGULFING"))

        return {
            "ema_trend": "BULLISH" if ema9[-2] > ema21[-2] else "BEARISH",
            "rsi": round(float(rsi14), 1),
            "adx": round(float(adx14), 1),
            "body_ok": body_ratio >= 0.50,
            "not_overextended": extension_ratio <= 2.2,
            "pa_pattern": pa_pattern,
            "near_resistance": near_resistance,
            "near_support": near_support,
            "swept_high_unconfirmed": swept_high_unconfirmed,
            "swept_low_unconfirmed": swept_low_unconfirmed,
            "confirmed_top_reversal": confirmed_top_reversal,
            "confirmed_bottom_reversal": confirmed_bottom_reversal,
            "is_green": c[-2] > o[-2]
        }

    def generate_final_signal(self):
        h4_trend, h4_reason = self.analyze_h4_trend()
        vp = self.analyze_volume_profile_and_delta()
        smc = self.analyze_smc_ict()
        classic = self.analyze_classic_and_pa()

        bull_score = 0
        bear_score = 0
        reasons = [f"🧭 فريم H4: {h4_reason}"]

        if "BULLISH" in h4_trend:
            bull_score += 30 if h4_trend == "BULLISH" else 15
        elif "BEARISH" in h4_trend:
            bear_score += 30 if h4_trend == "BEARISH" else 15

        if vp.get("volume_source") == "REAL":
            if vp["position"] == "ABOVE_POC":
                bull_score += 10
                reasons.append(f"📊 السعر فوق POC ({vp['poc']:.5g})")
            elif vp["position"] == "BELOW_POC":
                bear_score += 10
                reasons.append(f"📊 السعر تحت POC ({vp['poc']:.5g})")

        if vp["delta_bias"] == "BUY_MOMENTUM":
            bull_score += 15
            reasons.append(f"⚡ زخم شراء مسيطر ({vp['buy_pct']}%)")
        elif vp["delta_bias"] == "SELL_MOMENTUM":
            bear_score += 15
            reasons.append(f"⚡ زخم بيع مسيطر ({100 - vp['buy_pct']:.1f}%)")

        if smc["sweep"] == "BULLISH_SWEEP":
            bull_score += 10
            reasons.append("💧 سحب سيولة شرائي (Liquidity Sweep)")
        elif smc["sweep"] == "BEARISH_SWEEP":
            bear_score += 10
            reasons.append("💧 سحب سيولة بيعي (Liquidity Sweep)")

        if "BULLISH" in smc["structure"]:
            bull_score += 8
            reasons.append(f"🏗️ هيكل صاعد ({smc['structure']})")
        elif "BEARISH" in smc["structure"]:
            bear_score += 8
            reasons.append(f"🏗️ هيكل هابط ({smc['structure']})")

        if smc["fvg"] == "BULLISH_FVG" or smc["order_block"] == "BULLISH_OB":
            bull_score += 7
            reasons.append(f"🎯 منطقة مؤسسية ({smc['fvg']} / {smc['order_block']})")
        elif smc["fvg"] == "BEARISH_FVG" or smc["order_block"] == "BEARISH_OB":
            bear_score += 7
            reasons.append(f"🎯 منطقة مؤسسية ({smc['fvg']} / {smc['order_block']})")

        if classic["ema_trend"] == "BULLISH" and classic["is_green"] and 45 <= classic["rsi"] <= 70:
            bull_score += 12
        elif classic["ema_trend"] == "BEARISH" and not classic["is_green"] and 30 <= classic["rsi"] <= 55:
            bear_score += 12

        if classic["pa_pattern"] == "BULLISH_ENGULFING":
            bull_score += 8
            reasons.append("🕯️ شمعة ابتلاع شرائي")
        elif classic["pa_pattern"] == "BEARISH_ENGULFING":
            bear_score += 8
            reasons.append("🕯️ شمعة ابتلاع بيعي")

        if not classic["body_ok"] or not classic["not_overextended"] or classic["adx"] < 20:
            return {
                "signal": "WAIT",
                "confidence": max(bull_score, bear_score),
                "reasons": reasons + [f"⚠️ فلتر الأمان: ADX={classic['adx']} أو الشمعة ضعيفة/متمددة"]
            }

        now_utc = datetime.now(timezone.utc)
        if (now_utc.hour == 21 and now_utc.minute >= 45) or (now_utc.hour == 22 and now_utc.minute <= 30) or (now_utc.weekday() == 4 and now_utc.hour >= 20) or (now_utc.weekday() == 6 and now_utc.hour <= 22):
            return {"signal": "WAIT", "confidence": 0, "reasons": ["⛔ حظر وقت خطر السوق (Rollover / إغلاق أو افتتاح أسبوعي)"]}
        if h4_trend == "BEARISH" and bull_score > bear_score:
            return {"signal": "WAIT", "confidence": 0, "reasons": reasons + ["⛔ ممنوع الشراء: H4 في ترند هابط مؤكد"]}
        if h4_trend == "BULLISH" and bear_score > bull_score:
            return {"signal": "WAIT", "confidence": 0, "reasons": reasons + ["⛔ ممنوع البيع: H4 في ترند صاعد مؤكد"]}

        if classic.get("confirmed_bottom_reversal"):
            bull_score += 15
            reasons.append("✅ تأكيد انعكاس بعد سحب سيولة القاع")
        if classic.get("confirmed_top_reversal"):
            bear_score += 15
            reasons.append("✅ تأكيد انعكاس بعد سحب سيولة القمة")

        if classic.get("swept_high_unconfirmed") and bull_score > bear_score:
            return {"signal": "WAIT", "confidence": 0, "reasons": reasons + ["⏳ انتظار تأكيد إغلاق عند أقصى صعود (سحب سيولة)"]}
        if classic.get("swept_low_unconfirmed") and bear_score > bull_score:
            return {"signal": "WAIT", "confidence": 0, "reasons": reasons + ["⏳ انتظار تأكيد إغلاق عند أدنى نزول (سحب سيولة)"]}

        if bull_score >= 65 and bull_score > bear_score and not classic["near_resistance"]:
            return {"signal": "CALL", "confidence": min(bull_score, 100), "reasons": reasons}
        elif bear_score >= 65 and bear_score > bull_score and not classic["near_support"]:
            return {"signal": "PUT", "confidence": min(bear_score, 100), "reasons": reasons}

        return {
            "signal": "WAIT",
            "confidence": max(bull_score, bear_score),
            "reasons": reasons + ["⏳ لم تكتمل نقاط التأكيد (أقل من 65%) أو السعر عند منطقة ارتداد"]
        }

    def generate_scalping_signal(self):
        """
        محرك السكالبينج اللحظي فائق السرعة (Ultra-Scalping)
        يقرأ الشمعة الحية والمغلقة مع كسر النطاق المصغر وزخم الفوليوم
        """
        o, h, l, c, v = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close'], self.ltf['volume']
        if len(c) < 15:
            return {"signal": "WAIT", "confidence": 0, "reasons": ["بيانات غير كافية"]}

        ema5 = self._ema(c, 5)
        ema13 = self._ema(c, 13)

        # فحص الشمعة الحية (-1) والشمعة المغلقة (-2)
        live_o, live_h, live_l, live_c, live_v = o[-1], h[-1], l[-1], c[-1], v[-1]
        prev_o, prev_h, prev_l, prev_c = o[-2], h[-2], l[-2], c[-2]

        live_range = max(live_h - live_l, 1e-9)
        live_body = abs(live_c - live_o)
        live_body_ratio = live_body / live_range

        prev_range = max(prev_h - prev_l, 1e-9)
        prev_body_ratio = abs(prev_c - prev_o) / prev_range

        # أعلى قمة وأدنى قاع لآخر 5 دقائق (Micro-Breakout)
        micro_high = np.max(h[-6:-1])
        micro_low = np.min(l[-6:-1])

        # متوسط الفوليوم لآخر 10 دقائق
        avg_vol = max(np.mean(v[-11:-1]), 1e-9)
        vol_spike = self.ltf_has_real_vol and (live_v >= (avg_vol * 1.15) or v[-2] >= (avg_vol * 1.3))

        # زخم الشراء/البيع اللحظي في آخر 3 شموع
        vp = self.analyze_volume_profile_and_delta(lookback=20, bins=12)

        # حساب الذيول والنماذج اللحظية السريعة (صفقات أقل من 30 ثانية)
        upper_wick = live_h - max(live_o, live_c)
        lower_wick = min(live_o, live_c) - live_l
        bull_engulf = (live_c > live_o and prev_c < prev_o and live_c >= prev_o and live_o <= prev_c)
        bear_engulf = (live_c < live_o and prev_c > prev_o and live_c <= prev_o and live_o >= prev_c)
        bull_wick = (lower_wick / live_range >= 0.55 and live_c >= live_o and live_c > ema5[-1])
        bear_wick = (upper_wick / live_range >= 0.55 and live_c <= live_o and live_c < ema5[-1])
        bull_impulse = (live_c > live_o and live_body_ratio >= 0.60 and live_c > ema5[-1])
        bear_impulse = (live_c < live_o and live_body_ratio >= 0.60 and live_c < ema5[-1])

        # شروط الشراء السريع (CALL Scalping)
        bull_live = (live_c > live_o and live_body_ratio >= 0.55 and live_c > prev_h) or bull_impulse or bull_engulf or bull_wick
        bull_closed = (prev_c > prev_o and prev_body_ratio >= 0.55 and prev_c > micro_high)
        bull_trend = (live_c > ema5[-1])

        # شروط البيع السريع (PUT Scalping)
        bear_live = (live_c < live_o and live_body_ratio >= 0.55 and live_c < prev_l) or bear_impulse or bear_engulf or bear_wick
        bear_closed = (prev_c < prev_o and prev_body_ratio >= 0.55 and prev_c < micro_low)
        bear_trend = (live_c < ema5[-1])

        if bull_trend and (bull_live or bull_closed) and vp["delta_bias"] != "SELL_MOMENTUM":
            conf = 88 if (bull_live and vol_spike) else 76
            return {
                "signal": "CALL",
                "confidence": conf,
                "reasons": [
                    "⚡ سكالبينج لحظي: انفجار زخم شرائي",
                    f"📈 السعر فوق EMA5/13 وكسر نطاق 5 دقائق ({micro_high:.5g})",
                    f"🔥 قوة الشراء اللحظية: {vp['buy_pct']}%"
                ]
            }

        if bear_trend and (bear_live or bear_closed) and vp["delta_bias"] != "BUY_MOMENTUM":
            conf = 88 if (bear_live and vol_spike) else 76
            return {
                "signal": "PUT",
                "confidence": conf,
                "reasons": [
                    "⚡ سكالبينج لحظي: انفجار زخم بيعي",
                    f"📉 السعر تحت EMA5/13 وكسر قاع 5 دقائق ({micro_low:.5g})",
                    f"🔥 قوة البيع اللحظية: {100 - vp['buy_pct']:.1f}%"
                ]
            }

        return {
            "signal": "WAIT",
            "confidence": 40,
            "reasons": ["⏳ لا يوجد انفجار زخم سكالبينج حالياً (تذبذب داخل النطاق)"]
        }


