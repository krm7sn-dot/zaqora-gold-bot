import datetime
from gold_bot.market_session import is_rollover_window
import numpy as np

class GoldUltraEngine:
    def __init__(
        self,
        candles_ltf: list,
        candles_h4: list,
        dxy_candles: list = None,
        *,
        candles_are_closed: bool = False,
    ):
        self._data_error = None
        self.has_real_vol = False
        self.candles_are_closed = bool(candles_are_closed)
        self.dxy = None

        try:
            self.ltf, self.has_real_vol = self._to_arrays(candles_ltf)
            self.h4, _ = self._to_arrays(candles_h4)
            if candles_are_closed:
                self.ltf = self._append_closed_bar_sentinel(self.ltf)
                self.h4 = self._append_closed_bar_sentinel(self.h4)
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            self._data_error = str(exc)
            self.ltf = self._empty_arrays()
            self.h4 = self._empty_arrays()

        if dxy_candles:
            try:
                self.dxy, _ = self._to_arrays(dxy_candles)
                if candles_are_closed:
                    self.dxy = self._append_closed_bar_sentinel(self.dxy)
            except (TypeError, ValueError, KeyError, OverflowError):
                self.dxy = None

    @staticmethod
    def _empty_arrays():
        empty = np.array([], dtype=float)
        return {
            "open": empty.copy(),
            "high": empty.copy(),
            "low": empty.copy(),
            "close": empty.copy(),
            "volume": empty.copy(),
            "dt": [],
        }

    @staticmethod
    def _append_closed_bar_sentinel(arrays):
        """Preserve the engine's live-tail indexing when inputs are all closed bars.

        The duplicate is internal only: it lets existing [-2] calculations point
        at the newest real closed candle without changing strategy conditions.
        """
        if not len(arrays.get("close", ())):
            return arrays
        return {
            key: ([*values, values[-1]] if key == "dt"
                  else np.append(values, values[-1]))
            for key, values in arrays.items()
        }

    def _to_arrays(self, candles):
        if not isinstance(candles, (list, tuple)) or not candles:
            raise ValueError("قائمة الشموع فارغة أو غير صالحة")

        required = ("open", "high", "low", "close")
        rows = []
        for index, candle in enumerate(candles):
            if not isinstance(candle, dict):
                raise ValueError(f"شمعة غير صالحة عند الفهرس {index}")

            values = {}
            for key in required:
                if key not in candle:
                    raise ValueError(f"الحقل {key} مفقود في الشمعة {index}")
                try:
                    value = float(candle[key])
                except (TypeError, ValueError, OverflowError):
                    raise ValueError(f"قيمة {key} غير رقمية في الشمعة {index}")
                if not np.isfinite(value):
                    raise ValueError(f"قيمة {key} غير محدودة في الشمعة {index}")
                values[key] = value

            if values["high"] < max(values["open"], values["close"]):
                raise ValueError(f"High غير منطقي في الشمعة {index}")
            if values["low"] > min(values["open"], values["close"]):
                raise ValueError(f"Low غير منطقي في الشمعة {index}")
            if values["high"] < values["low"]:
                raise ValueError(f"نطاق OHLC غير منطقي في الشمعة {index}")

            try:
                volume = float(candle.get("volume", 0))
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"حجم غير رقمي في الشمعة {index}")
            if not np.isfinite(volume) or volume < 0:
                raise ValueError(f"حجم غير صالح في الشمعة {index}")

            values["volume"] = volume
            values["volume_source"] = str(candle.get("volume_source") or "").strip().lower()
            rows.append(values)

        arrays = {
            key: np.array([row[key] for row in rows], dtype=float)
            for key in ("open", "high", "low", "close", "volume")
        }
        arrays["dt"] = [str(c.get("datetime", "")) for c in candles]

        real_volume_sources = {"real", "provider_real", "exchange_real", "tick_real"}
        has_real_vol = bool(rows) and all(
            row["volume"] > 0 and row["volume_source"] in real_volume_sources
            for row in rows
        )

        return arrays, has_real_vol

    def _ema(self, arr, span):
        alpha = 2.0 / (span + 1.0)
        out = np.zeros_like(arr)
        out[0] = arr[0]
        for i in range(1, len(arr)):
            out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
        return out

    def _swings(self, data, left=3, right=2):
        h, l = data['high'], data['low']
        sh, sl = [], []
        for i in range(left, len(h) - right):
            if h[i] == np.max(h[i - left : i + right + 1]):
                sh.append((i, h[i]))
            if l[i] == np.min(l[i - left : i + right + 1]):
                sl.append((i, l[i]))
        return sh, sl

    def _atr_ratio(self):
        h, l, c = self.ltf['high'][:-1], self.ltf['low'][:-1], self.ltf['close'][:-1]
        if len(c) < 25:
            return 1.0
        tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
        atr_now = float(np.mean(tr[-5:]))
        atr_avg = max(float(np.mean(tr[-25:])), 1e-7)
        return atr_now / atr_avg

    def analyze_macro_cycles_and_fib(self):
        h4_swing_data = self.h4
        if self.candles_are_closed:
            # The internal duplicate preserves [-2] indexing only; it is not
            # an independent candle and cannot confirm a new swing point.
            h4_swing_data = {
                "high": self.h4["high"][:-1],
                "low": self.h4["low"][:-1],
            }
        sh, sl = self._swings(h4_swing_data, 3, 2)
        c_h4 = self.h4['close']
        ema50 = self._ema(c_h4, 50)

        h4_bias = "NEUTRAL"
        if sh and sl:
            last_h, last_l = sh[-1][1], sl[-1][1]
            curr = c_h4[-2] if len(c_h4) >= 2 else c_h4[-1]
            if curr < last_l:
                h4_bias = "BEARISH"
            elif curr > last_h:
                h4_bias = "BULLISH"
            else:
                h4_bias = "BULLISH_WEAK" if curr > ema50[-2] else "BEARISH_WEAK"

        swing_hi = np.max(self.ltf['high'][-50:-1])
        swing_lo = np.min(self.ltf['low'][-50:-1])
        diff = max(swing_hi - swing_lo, 1e-7)
        fib_50 = swing_hi - diff * 0.50
        fib_618 = swing_hi - diff * 0.618
        fib_786 = swing_hi - diff * 0.786
        curr_p = self.ltf['close'][-2]
        in_golden_pocket = (fib_786 <= curr_p <= fib_50)

        return {"h4_bias": h4_bias, "fib_618": round(fib_618, 5), "in_golden_pocket": in_golden_pocket}

    def analyze_classic_patterns_and_traps(self):
        o, h, l, c = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close']
        sub = {k: v[:-1] for k, v in self.ltf.items() if k != 'dt'}
        sh, sl = self._swings(sub, 2, 2)
        n = len(sub['close'])

        pattern = "NONE"
        trap = "NONE"
        tol = float(c[-2]) * 0.0006

        if len(sh) >= 2 and (n - 1 - sh[-1][0]) <= 8:
            h1, h2 = sh[-2][1], sh[-1][1]
            neckline = min(l[sh[-2][0]:sh[-1][0]])
            if abs(h1 - h2) <= tol and c[-2] < neckline and c[-3] >= neckline:
                pattern = "DOUBLE_TOP"
        if len(sl) >= 2 and (n - 1 - sl[-1][0]) <= 8:
            l1, l2 = sl[-2][1], sl[-1][1]
            neckline = max(h[sl[-2][0]:sl[-1][0]])
            if abs(l1 - l2) <= tol and c[-2] > neckline and c[-3] <= neckline:
                pattern = "DOUBLE_BOTTOM"

        body1 = abs(c[-2] - o[-2])
        rng1 = max(h[-2] - l[-2], 1e-7)
        upper_wick = h[-2] - max(o[-2], c[-2])
        lower_wick = min(o[-2], c[-2]) - l[-2]

        candle_type = "NORMAL"
        if lower_wick >= body1 * 2.2 and upper_wick <= body1 * 0.5 and body1 / rng1 > 0.08:
            candle_type = "HAMMER_OR_BULL_PINBAR"
        elif upper_wick >= body1 * 2.2 and lower_wick <= body1 * 0.5 and body1 / rng1 > 0.08:
            candle_type = "SHOOTING_STAR_OR_BEAR_PINBAR"
        elif c[-2] > o[-2] and c[-3] < o[-3] and c[-2] >= o[-3] and o[-2] <= c[-3]:
            candle_type = "BULLISH_ENGULFING"
        elif c[-2] < o[-2] and c[-3] > o[-3] and c[-2] <= o[-3] and o[-2] >= c[-3]:
            candle_type = "BEARISH_ENGULFING"

        prev_20_hi = np.max(h[-22:-3])
        prev_20_lo = np.min(l[-22:-3])
        if (h[-3] > prev_20_hi or h[-2] > prev_20_hi) and c[-2] < prev_20_hi and c[-2] < o[-2]:
            trap = "BULL_TRAP_FAKEOUT"
        elif (l[-3] < prev_20_lo or l[-2] < prev_20_lo) and c[-2] > prev_20_lo and c[-2] > o[-2]:
            trap = "BEAR_TRAP_FAKEOUT"

        return {"chart_pattern": pattern, "candle_type": candle_type, "trap": trap}

    def analyze_ict_smc_full(self):
        o, h, l, c = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close']
        sub = {k: v[:-1] for k, v in self.ltf.items() if k != 'dt'}
        sh, sl = self._swings(sub, 2, 2)

        rng_hi = np.max(h[-40:-1])
        rng_lo = np.min(l[-40:-1])
        eq = (rng_hi + rng_lo) / 2.0
        zone = "DISCOUNT" if c[-2] < eq else "PREMIUM"

        sweep, structure, fvg, ob = "NONE", "NONE", "NONE", "NONE"
        if sh and h[-2] > sh[-1][1] and c[-2] < sh[-1][1]:
            sweep = "BEARISH_LIQUIDITY_RAID"
        if sl and l[-2] < sl[-1][1] and c[-2] > sl[-1][1]:
            sweep = "BULLISH_LIQUIDITY_RAID"

        if len(sh) >= 2 and len(sl) >= 2:
            if c[-2] > sh[-1][1] and c[-3] <= sh[-1][1]:
                structure = "MSS_CHOCH_BULL" if sh[-1][1] < sh[-2][1] else "BOS_BULL"
            elif c[-2] < sl[-1][1] and c[-3] >= sl[-1][1]:
                structure = "MSS_CHOCH_BEAR" if sl[-1][1] > sl[-2][1] else "BOS_BEAR"

        if l[-2] > h[-4] and c[-3] > o[-3]:
            fvg = "BULLISH_FVG"
        elif h[-2] < l[-4] and c[-3] < o[-3]:
            fvg = "BEARISH_FVG"

        b1, b2 = abs(c[-2] - o[-2]), abs(c[-3] - o[-3])
        if c[-3] < o[-3] and c[-2] > o[-2] and b1 > b2 * 1.4 and c[-2] > h[-3]:
            ob = "BULLISH_OB"
        elif c[-3] > o[-3] and c[-2] < o[-2] and b1 > b2 * 1.4 and c[-2] < l[-3]:
            ob = "BEARISH_OB"

        return {"zone": zone, "sweep": sweep, "structure": structure, "fvg": fvg, "ob": ob}

    def analyze_volume_profile_full(self):
        if not self.has_real_vol:
            return {"poc": None, "buy_pct": 50.0}

        c, h, l, v = self.ltf['close'][-61:-1], self.ltf['high'][-61:-1], self.ltf['low'][-61:-1], self.ltf['volume'][-61:-1]
        p_min, p_max = np.min(l), np.max(h)
        if p_max == p_min:
            return {"poc": p_max, "buy_pct": 50.0}
        hist, edges = np.histogram(c, bins=24, range=(p_min, p_max), weights=v)
        poc_idx = int(np.argmax(hist))
        poc = (edges[poc_idx] + edges[poc_idx + 1]) / 2.0

        rng10 = np.maximum(self.ltf['high'][-11:-1] - self.ltf['low'][-11:-1], 1e-7)
        buy_r = (self.ltf['close'][-11:-1] - self.ltf['low'][-11:-1]) / rng10
        b_vol = np.sum(self.ltf['volume'][-11:-1] * buy_r)
        s_vol = np.sum(self.ltf['volume'][-11:-1] * (1.0 - buy_r))
        buy_pct = (b_vol / max(b_vol + s_vol, 1e-7)) * 100.0
        return {"poc": round(poc, 5), "buy_pct": round(float(buy_pct), 1)}

    def evaluate_gold(self) -> dict:
        if self._data_error:
            return {
                "signal": "WAIT",
                "confidence": 0,
                "notes": [f"بيانات الشموع غير صالحة: {self._data_error}"],
            }

        if len(self.ltf["close"]) < 62:
            return {
                "signal": "WAIT",
                "confidence": 0,
                "notes": ["بيانات LTF غير كافية (الحد الأدنى 62 شمعة)"],
            }

        if len(self.h4["close"]) < 6:
            return {
                "signal": "WAIT",
                "confidence": 0,
                "notes": ["بيانات H4 غير كافية (الحد الأدنى 6 شموع)"],
            }

        if is_rollover_window():
            return {"signal": "WAIT", "confidence": 50, "notes": ["🛑 فترة التمديد الليلي (Rollover) - سبريد مرتفع"]}

        atr_r = self._atr_ratio()
        if atr_r < 0.55:
            return {"signal": "WAIT", "confidence": 50, "notes": [f"😴 تذبذب السوق منخفض جداً (ATR {atr_r:.2f}x)"]}

        call_pts, put_pts = 0.0, 0.0
        call_trigger, put_trigger = False, False
        notes = []
        curr = float(self.ltf["close"][-2])

        m = self.analyze_macro_cycles_and_fib()
        h4 = m["h4_bias"]
        if "BULLISH" in h4:
            call_pts += 1.4 if "WEAK" not in h4 else 0.7
            notes.append(f"📈 اتجاه H4 صاعد ({h4})")
        elif "BEARISH" in h4:
            put_pts += 1.4 if "WEAK" not in h4 else 0.7
            notes.append(f"📉 اتجاه H4 هابط ({h4})")

        if m["in_golden_pocket"]:
            if "BULLISH" in h4:
                call_pts += 1.2
                notes.append(f"✨ ارتداد من الجيب الذهبي Fib 0.618 ({m['fib_618']})")
            elif "BEARISH" in h4:
                put_pts += 1.2
                notes.append(f"✨ ارتداد من الجيب الذهبي Fib 0.618 ({m['fib_618']})")

        c = self.analyze_classic_patterns_and_traps()
        if c["trap"] == "BEAR_TRAP_FAKEOUT":
            call_pts += 2.6
            call_trigger = True
            notes.append("🪤 مصيدة بيعية حديثة (كسر كاذب للأسفل)")
        elif c["trap"] == "BULL_TRAP_FAKEOUT":
            put_pts += 2.6
            put_trigger = True
            notes.append("🪤 مصيدة شرائية حديثة (كسر كاذب للأعلى)")

        if "BULLISH" in c["candle_type"] or "HAMMER" in c["candle_type"]:
            call_pts += 1.1
            notes.append(f"🕯️ شمعة انعكاس صاعدة ({c['candle_type']})")
        elif "BEARISH" in c["candle_type"] or "SHOOTING" in c["candle_type"]:
            put_pts += 1.1
            notes.append(f"🕯️ شمعة انعكاس هابطة ({c['candle_type']})")

        if c["chart_pattern"] == "DOUBLE_BOTTOM":
            call_pts += 2.0
            call_trigger = True
            notes.append("📐 اختراق خط عنق قاع مزدوج حديث")
        elif c["chart_pattern"] == "DOUBLE_TOP":
            put_pts += 2.0
            put_trigger = True
            notes.append("📐 كسر خط عنق قمة مزدوجة حديثة")

        ict = self.analyze_ict_smc_full()
        for val, weight, label in [
            (ict["sweep"], 2.5, "💧 سحب سيولة فوري"),
            (ict["structure"], 2.2, "🏛️ كسر هيكل لحظي"),
            (ict["fvg"], 1.8, "⚡ فجوة FVG حديثة"),
            (ict["ob"], 1.6, "🧱 شمعة زخم مؤسسي"),
        ]:
            if val != "NONE":
                if "BULL" in val:
                    call_pts += weight
                    call_trigger = True
                    notes.append(f"{label} صاعد ({val})")
                elif "BEAR" in val:
                    put_pts += weight
                    put_trigger = True
                    notes.append(f"{label} هابط ({val})")

        vp = self.analyze_volume_profile_full()
        if self.has_real_vol:
            if curr > vp["poc"] and vp["buy_pct"] >= 56:
                call_pts += 1.0
                notes.append(f"📊 فوق POC ({vp['poc']}) بزخم شراء {vp['buy_pct']}%")
            elif curr < vp["poc"] and vp["buy_pct"] <= 44:
                put_pts += 1.0
                notes.append(f"📊 تحت POC ({vp['poc']}) بضغط بيع {100 - vp['buy_pct']:.1f}%")

        diff = abs(call_pts - put_pts)
        score_pct = int(round(min(95, 50 + diff * 8.5)))

        if call_pts > put_pts and call_trigger and diff >= 2.4 and score_pct >= 70:
            sig = "CALL"
            conf = score_pct
        elif put_pts > call_pts and put_trigger and diff >= 2.4 and score_pct >= 70:
            sig = "PUT"
            conf = score_pct
        else:
            sig = "WAIT"
            conf = min(64, score_pct)
            notes.insert(0, "⏳ انتظار محفز هيكلي حديث في نفس اتجاه الصفقة")

        return {"signal": sig, "confidence": conf, "notes": notes}


