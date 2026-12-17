import datetime
import numpy as np

class GoldUltraEngine:
    def __init__(self, candles_ltf: list, candles_h4: list, dxy_candles: list = None):
        self.ltf = self._to_arrays(candles_ltf)
        self.h4 = self._to_arrays(candles_h4 if candles_h4 else candles_ltf)
        self.dxy = self._to_arrays(dxy_candles) if dxy_candles else None

    def _to_arrays(self, candles):
        o = np.array([float(c['open']) for c in candles], dtype=float)
        h = np.array([float(c['high']) for c in candles], dtype=float)
        l = np.array([float(c['low']) for c in candles], dtype=float)
        c = np.array([float(c['close']) for c in candles], dtype=float)
        v = np.array([float(c.get('volume', 0)) for c in candles], dtype=float)
        dt = [str(c.get('datetime', '')) for c in candles]
        self.has_real_vol = np.sum(v) > 0
        if not self.has_real_vol:
            eps = max(float(np.mean(c)) * 1e-6, 1e-7)
            v = np.maximum(h - l, eps) * 10000.0
        return {'open': o, 'high': h, 'low': l, 'close': c, 'volume': v, 'dt': dt}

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
        sh, sl = self._swings(self.h4, 3, 2)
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
        tol = float(c[-2]) * 0.0005

        # اشتراط حداثة النموذج (القمة/القاع الثاني ضمن آخر 8 شموع والكسر في الشمعة المغلقة الأخيرة)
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
        # سحب السيولة في الشمعة المغلقة الأخيرة فقط
        if sh and h[-2] > sh[-1][1] and c[-2] < sh[-1][1]:
            sweep = "BEARISH_LIQUIDITY_RAID"
        if sl and l[-2] < sl[-1][1] and c[-2] > sl[-1][1]:
            sweep = "BULLISH_LIQUIDITY_RAID"

        # كسر الهيكل BOS/MSS لحظة الكسر الفعلي (الشمعة المغلقة الأخيرة كسرت والسابقة لم تكسر)
        if len(sh) >= 2 and len(sl) >= 2:
            if c[-2] > sh[-1][1] and c[-3] <= sh[-1][1]:
                structure = "MSS_CHOCH_BULL" if sh[-1][1] < sh[-2][1] else "BOS_BULL"
            elif c[-2] < sl[-1][1] and c[-3] >= sl[-1][1]:
                structure = "MSS_CHOCH_BEAR" if sl[-1][1] > sl[-2][1] else "BOS_BEAR"

        # فجوة FVG حديثة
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
        # 1. حظر ساعات التمديد (Rollover: 21:00 - 23:59 UTC)
        utc_hr = datetime.datetime.now(datetime.timezone.utc).hour
        if 21 <= utc_hr <= 23:
            return {"signal": "WAIT", "confidence": 50, "notes": ["🛑 فترة التمديد الليلي (Rollover) - سبريد مرتفع وسيولة ضعيفة"]}

        # 2. فلتر التذبذب ATR (منع الدخول في سوق ميت)
        atr_r = self._atr_ratio()
        if atr_r < 0.55:
            return {"signal": "WAIT", "confidence": 50, "notes": [f"😴 تذبذب السوق منخفض جداً (ATR {atr_r:.2f}x)"]}

        call_pts, put_pts = 0.0, 0.0
        notes = []
        has_fresh_trigger = False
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
            has_fresh_trigger = True
            notes.append("🪤 مصيدة بيعية حديثة (كسر كاذب للأسفل)")
        elif c["trap"] == "BULL_TRAP_FAKEOUT":
            put_pts += 2.6
            has_fresh_trigger = True
            notes.append("🪤 مصيدة شرائية حديثة (كسر كاذب للأعلى)")

        if "BULLISH" in c["candle_type"] or "HAMMER" in c["candle_type"]:
            call_pts += 1.1
            notes.append(f"🕯️ شمعة انعكاس صاعدة ({c['candle_type']})")
        elif "BEARISH" in c["candle_type"] or "SHOOTING" in c["candle_type"]:
            put_pts += 1.1
            notes.append(f"🕯️ شمعة انعكاس هابطة ({c['candle_type']})")

        if c["chart_pattern"] == "DOUBLE_BOTTOM":
            call_pts += 2.0
            has_fresh_trigger = True
            notes.append("📐 اختراق خط عنق قاع مزدوج حديث")
        elif c["chart_pattern"] == "DOUBLE_TOP":
            put_pts += 2.0
            has_fresh_trigger = True
            notes.append("📐 كسر خط عنق قمة مزدوجة حديثة")

        ict = self.analyze_ict_smc_full()
        for val, weight, label in [
            (ict["sweep"], 2.5, "💧 سحب سيولة فوري"),
            (ict["structure"], 2.2, "🏛️ كسر هيكل لحظي"),
            (ict["fvg"], 1.8, "⚡ فجوة FVG حديثة"),
            (ict["ob"], 1.6, "🧱 أوردر بلوك"),
        ]:
            if val != "NONE":
                has_fresh_trigger = True
                if "BULL" in val:
                    call_pts += weight
                    notes.append(f"{label} صاعد ({val})")
                elif "BEAR" in val:
                    put_pts += weight
                    notes.append(f"{label} هابط ({val})")

        vp = self.analyze_volume_profile_full()
        vol_weight = 1.0 if self.has_real_vol else 0.5
        if curr > vp["poc"] and vp["buy_pct"] >= 56:
            call_pts += vol_weight
            notes.append(f"📊 فوق POC ({vp['poc']}) بزخم شراء {vp['buy_pct']}%")
        elif curr < vp["poc"] and vp["buy_pct"] <= 44:
            put_pts += vol_weight
            notes.append(f"📊 تحت POC ({vp['poc']}) بضغط بيع {100 - vp['buy_pct']:.1f}%")

        # حساب درجة التوافق (Confluence Score) بواقعية
        diff = abs(call_pts - put_pts)
        score_pct = int(round(min(95, 50 + diff * 8.5)))

        if not has_fresh_trigger or diff < 2.4 or score_pct < 70:
            sig = "WAIT"
            conf = min(64, score_pct)
            if not has_fresh_trigger:
                notes.insert(0, "⏳ انتظار محفز هيكلي حديث (سحب سيولة أو كسر هيكل في الشمعة الأخيرة)")
        elif call_pts > put_pts:
            sig = "CALL"
            conf = score_pct
        else:
            sig = "PUT"
            conf = score_pct

        if not notes:
            notes.append("⚖️ توازن في السيولة والمؤشرات")

        return {"signal": sig, "confidence": conf, "notes": notes}
