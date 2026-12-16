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
        if np.sum(v) == 0:
            v = np.maximum(h - l, 0.01) * 1000.0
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

    # ==========================================================
    # 1 & 8. دورات السوق + اتجاه H4 + فيبوناتشي + العرض والطلب
    # ==========================================================
    def analyze_macro_cycles_and_fib(self):
        sh, sl = self._swings(self.h4, 3, 2)
        c_h4 = self.h4['close']
        ema50 = self._ema(c_h4, 50)
        ema200 = self._ema(c_h4, min(200, len(c_h4)))

        h4_bias = "NEUTRAL"
        h4_desc = "نطاق عرضي على H4"
        if sh and sl:
            last_h, last_l = sh[-1][1], sl[-1][1]
            curr = c_h4[-2] if len(c_h4) >= 2 else c_h4[-1]
            if curr < last_l:
                h4_bias = "BEARISH"
                h4_desc = f"إغلاق H4 ({curr:.2f}) تحت آخر قاع ({last_l:.2f})"
            elif curr > last_h:
                h4_bias = "BULLISH"
                h4_desc = f"إغلاق H4 ({curr:.2f}) فوق آخر قمة ({last_h:.2f})"
            else:
                h4_bias = "BULLISH_WEAK" if curr > ema50[-2] else "BEARISH_WEAK"
                h4_desc = f"داخل هيكل H4 ({'أعلى' if 'BULL' in h4_bias else 'أدنى'} EMA50)"

        # دورة السوق (Wyckoff Market Cycle)
        recent_range = np.max(self.ltf['high'][-30:]) - np.min(self.ltf['low'][-30:])
        prev_range = max(np.max(self.ltf['high'][-60:-30]) - np.min(self.ltf['low'][-60:-30]), 0.1)
        if recent_range < prev_range * 0.65:
            cycle = "ACCUMULATION_OR_DISTRIBUTION"
        elif self.ltf['close'][-2] > self.ltf['close'][-15] and ema50[-1] >= ema200[-1]:
            cycle = "MARKUP_UPTREND"
        else:
            cycle = "MARKDOWN_DOWNTREND"

        # مستويات فيبوناتشي (Fibonacci 0.5 / 0.618 / 0.786)
        swing_hi = np.max(self.ltf['high'][-50:])
        swing_lo = np.min(self.ltf['low'][-50:])
        diff = max(swing_hi - swing_lo, 0.01)
        fib_50 = swing_hi - diff * 0.50
        fib_618 = swing_hi - diff * 0.618
        fib_786 = swing_hi - diff * 0.786
        curr_p = self.ltf['close'][-2]

        in_golden_pocket = (fib_786 <= curr_p <= fib_50)

        return {
            "h4_bias": h4_bias,
            "h4_desc": h4_desc,
            "cycle": cycle,
            "fib_618": round(fib_618, 2),
            "in_golden_pocket": in_golden_pocket,
            "swing_hi": swing_hi,
            "swing_lo": swing_lo
        }

    # ==========================================================
    # 2 & 5. الأنماط الكلاسيكية + الشموع اليابانية + كاشف الفخاخ
    # ==========================================================
    def analyze_classic_patterns_and_traps(self):
        o, h, l, c = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close']
        sh, sl = self._swings(self.ltf, 2, 2)

        pattern = "NONE"
        trap = "NONE"

        # القمة المزدوجة والقاع المزدوج (Double Top / Bottom)
        if len(sh) >= 2:
            h1, h2 = sh[-2][1], sh[-1][1]
            if abs(h1 - h2) <= 1.5 and c[-2] < min(l[sh[-2][0]:sh[-1][0]]):
                pattern = "DOUBLE_TOP"
        if len(sl) >= 2:
            l1, l2 = sl[-2][1], sl[-1][1]
            if abs(l1 - l2) <= 1.5 and c[-2] > max(h[sl[-2][0]:sl[-1][0]]):
                pattern = "DOUBLE_BOTTOM"

        # أنماط الشموع اليابانية (ابتلاع، مطرقة، بينوكيو، نجمة الصباح/المساء، دوجي)
        body1 = abs(c[-2] - o[-2])
        rng1 = max(h[-2] - l[-2], 0.01)
        upper_wick = h[-2] - max(o[-2], c[-2])
        lower_wick = min(o[-2], c[-2]) - l[-2]

        candle_type = "NORMAL"
        if body1 / rng1 <= 0.12:
            candle_type = "DOJI"
        elif lower_wick >= body1 * 2.2 and upper_wick <= body1 * 0.5:
            candle_type = "HAMMER_OR_BULL_PINBAR"
        elif upper_wick >= body1 * 2.2 and lower_wick <= body1 * 0.5:
            candle_type = "SHOOTING_STAR_OR_BEAR_PINBAR"
        elif c[-2] > o[-2] and c[-3] < o[-3] and c[-2] >= o[-3] and o[-2] <= c[-3]:
            candle_type = "BULLISH_ENGULFING"
        elif c[-2] < o[-2] and c[-3] > o[-3] and c[-2] <= o[-3] and o[-2] >= c[-3]:
            candle_type = "BEARISH_ENGULFING"
        elif len(c) >= 5 and c[-4] < o[-4] and abs(c[-3]-o[-3]) < abs(c[-4]-o[-4])*0.4 and c[-2] > o[-2] and c[-2] > (o[-4]+c[-4])/2:
            candle_type = "MORNING_STAR"
        elif len(c) >= 5 and c[-4] > o[-4] and abs(c[-3]-o[-3]) < abs(c[-4]-o[-4])*0.4 and c[-2] < o[-2] and c[-2] < (o[-4]+c[-4])/2:
            candle_type = "EVENING_STAR"

        # كشف الفخاخ والاختراق الكاذب (Bull Trap / Bear Trap / Fakeout)
        prev_20_hi = np.max(h[-22:-3])
        prev_20_lo = np.min(l[-22:-3])
        # اختراق قمة في الشمعة السابقة ثم إغلاق عكسي داخل النطاق
        if (h[-3] > prev_20_hi or h[-2] > prev_20_hi) and c[-2] < prev_20_hi and c[-2] < o[-2]:
            trap = "BULL_TRAP_FAKEOUT"
        elif (l[-3] < prev_20_lo or l[-2] < prev_20_lo) and c[-2] > prev_20_lo and c[-2] > o[-2]:
            trap = "BEAR_TRAP_FAKEOUT"

        return {
            "chart_pattern": pattern,
            "candle_type": candle_type,
            "trap": trap,
            "body_ratio": body1 / rng1
        }

    # ==========================================================
    # 3. مدرسة ICT & SMC الكاملة
    # ==========================================================
    def analyze_ict_smc_full(self):
        o, h, l, c = self.ltf['open'], self.ltf['high'], self.ltf['low'], self.ltf['close']
        sub = {k: v[:-1] for k, v in self.ltf.items() if k != 'dt'}
        sh, sl = self._swings(sub, 2, 2)

        # التسعير المتميز (Premium vs Discount & Equilibrium)
        rng_hi = np.max(h[-40:-1])
        rng_lo = np.min(l[-40:-1])
        eq = (rng_hi + rng_lo) / 2.0
        zone = "DISCOUNT" if c[-2] < eq else "PREMIUM"

        sweep = "NONE"
        idm = "NONE"
        structure = "NONE"
        fvg = "NONE"
        ob = "NONE"

        if sh:
            if h[-2] > sh[-1][1] and c[-2] < sh[-1][1]:
                sweep = "BEARISH_LIQUIDITY_RAID"
            if len(sh) >= 2 and h[-2] > sh[-1][1] and sh[-1][1] < sh[-2][1]:
                idm = "INDUCEMENT_TAKEN_HIGH"
        if sl:
            if l[-2] < sl[-1][1] and c[-2] > sl[-1][1]:
                sweep = "BULLISH_LIQUIDITY_RAID"
            if len(sl) >= 2 and l[-2] < sl[-1][1] and sl[-1][1] > sl[-2][1]:
                idm = "INDUCEMENT_TAKEN_LOW"

        if len(sh) >= 2 and len(sl) >= 2:
            if c[-2] > sh[-1][1]:
                structure = "MSS_CHOCH_BULL" if sh[-1][1] < sh[-2][1] else "BOS_BULL"
            elif c[-2] < sl[-1][1]:
                structure = "MSS_CHOCH_BEAR" if sl[-1][1] > sl[-2][1] else "BOS_BEAR"

        # FVG
        if l[-2] > h[-4] and c[-3] > o[-3]:
            fvg = "BULLISH_FVG"
        elif h[-2] < l[-4] and c[-3] < o[-3]:
            fvg = "BEARISH_FVG"

        # Order Block & Mitigation Block
        b1, b2 = abs(c[-2] - o[-2]), abs(c[-3] - o[-3])
        if c[-3] < o[-3] and c[-2] > o[-2] and b1 > b2 * 1.4 and c[-2] > h[-3]:
            ob = "BULLISH_OB"
        elif c[-3] > o[-3] and c[-2] < o[-2] and b1 > b2 * 1.4 and c[-2] < l[-3]:
            ob = "BEARISH_OB"

        return {
            "zone": zone,
            "eq": round(eq, 2),
            "sweep": sweep,
            "idm": idm,
            "structure": structure,
            "fvg": fvg,
            "ob": ob
        }

    # ==========================================================
    # 4. ملف الحجم الكامل (POC, VAH, VAL, HVN/LVN, Delta, MFI)
    # ==========================================================
    def analyze_volume_profile_full(self):
        c, h, l, v = self.ltf['close'][-60:], self.ltf['high'][-60:], self.ltf['low'][-60:], self.ltf['volume'][-60:]
        p_min, p_max = np.min(l), np.max(h)
        if p_max == p_min:
            return {"poc": p_max, "vah": p_max, "val": p_min, "node": "POC", "buy_pct": 50.0, "mfi": 50.0}

        hist, edges = np.histogram(c, bins=24, range=(p_min, p_max), weights=v)
        poc_idx = int(np.argmax(hist))
        poc = (edges[poc_idx] + edges[poc_idx + 1]) / 2.0

        total_v = np.sum(hist)
        cum_v = hist[poc_idx]
        low_i, high_i = poc_idx, poc_idx
        while cum_v < total_v * 0.70 and (low_i > 0 or high_i < len(hist) - 1):
            add_low = hist[low_i - 1] if low_i > 0 else -1
            add_high = hist[high_i + 1] if high_i < len(hist) - 1 else -1
            if add_high >= add_low:
                high_i += 1
                cum_v += hist[high_i]
            else:
                low_i -= 1
                cum_v += hist[low_i]

        val = edges[low_i]
        vah = edges[high_i + 1]

        curr = self.ltf['close'][-2]
        curr_bin = min(max(int((curr - p_min) / max(p_max - p_min, 0.01) * 24), 0), 23)
        node_type = "HVN" if hist[curr_bin] >= np.mean(hist) * 1.2 else ("LVN" if hist[curr_bin] <= np.mean(hist) * 0.6 else "NORMAL")

        rng10 = np.maximum(self.ltf['high'][-10:] - self.ltf['low'][-10:], 0.01)
        buy_r = (self.ltf['close'][-10:] - self.ltf['low'][-10:]) / rng10
        b_vol = np.sum(self.ltf['volume'][-10:] * buy_r)
        s_vol = np.sum(self.ltf['volume'][-10:] * (1.0 - buy_r))
        buy_pct = (b_vol / max(b_vol + s_vol, 0.01)) * 100.0

        tp = (self.ltf['high'] + self.ltf['low'] + self.ltf['close']) / 3.0
        rmf = tp * self.ltf['volume']
        pos_mf = np.sum(np.where(np.diff(tp[-15:]) > 0, rmf[-14:], 0.0))
        neg_mf = np.sum(np.where(np.diff(tp[-15:]) < 0, rmf[-14:], 0.0))
        mfi = 100.0 - (100.0 / (1.0 + (pos_mf / max(neg_mf, 0.01))))

        return {
            "poc": round(poc, 2),
            "vah": round(vah, 2),
            "val": round(val, 2),
            "node": node_type,
            "buy_pct": round(float(buy_pct), 1),
            "mfi": round(float(mfi), 1)
        }




    def evaluate_gold(self) -> dict:
        call_pts, put_pts = 0.0, 0.0
        notes = []
        curr = float(self.ltf["close"][-2])

        # 1. دورات السوق وفيبوناتشي والاتجاه العام
        try:
            m = self.analyze_macro_cycles_and_fib()
            h4 = str(m.get("h4_bias", ""))
            cyc = str(m.get("cycle", ""))
            fib = m.get("fib_618", 0)
            gp = bool(m.get("in_golden_pocket", False))

            if "BULLISH" in h4:
                call_pts += 2.0 if "STRONG" in h4 else 1.2
                notes.append(f"📈 اتجاه H4 صاعد ({h4})")
            elif "BEARISH" in h4:
                put_pts += 2.0 if "STRONG" in h4 else 1.2
                notes.append(f"📉 اتجاه H4 هابط ({h4})")

            if "UPTREND" in cyc or "ACCUMULATION" in cyc:
                call_pts += 1.2
            elif "DOWNTREND" in cyc or "DISTRIBUTION" in cyc:
                put_pts += 1.2

            if gp:
                if "BULLISH" in h4:
                    call_pts += 2.0
                    notes.append(f"✨ ارتداد من الجيب الذهبي Fib 0.618 ({fib})")
                elif "BEARISH" in h4:
                    put_pts += 2.0
                    notes.append(f"✨ ارتداد من الجيب الذهبي Fib 0.618 ({fib})")
        except Exception:
            pass

        # 2. الفخاخ السعرية والشموع والنماذج
        try:
            c = self.analyze_classic_patterns_and_traps()
            trap = str(c.get("trap", "NONE"))
            candle = str(c.get("candle_type", "NONE"))
            pat = str(c.get("chart_pattern", "NONE"))

            if trap != "NONE":
                if "BEAR_TRAP" in trap or "BULL" in trap:
                    call_pts += 2.5
                    notes.append(f"🪤 كشف مصيدة بيعية ({trap})")
                elif "BULL_TRAP" in trap or "BEAR" in trap:
                    put_pts += 2.5
                    notes.append(f"🪤 كشف مصيدة شرائية ({trap})")

            if "BULLISH" in candle or "HAMMER" in candle or "MORNING" in candle:
                call_pts += 1.5
                notes.append(f"🕯️ شمعة انعكاس صاعدة ({candle})")
            elif "BEARISH" in candle or "SHOOTING" in candle or "EVENING" in candle:
                put_pts += 1.5
                notes.append(f"🕯️ شمعة انعكاس هابطة ({candle})")

            if pat != "NONE":
                if any(w in pat for w in ("DOUBLE_BOTTOM", "INV_HEAD", "BULL", "WEDGE_FALLING")):
                    call_pts += 1.8
                    notes.append(f"📐 نموذج فني صاعد ({pat})")
                elif any(w in pat for w in ("DOUBLE_TOP", "HEAD_SHOULDERS", "BEAR", "WEDGE_RISING")):
                    put_pts += 1.8
                    notes.append(f"📐 نموذج فني هابط ({pat})")
        except Exception:
            pass

        # 3. مدرسة ICT / SMC الكاملة
        try:
            ict = self.analyze_ict_smc_full()
            zone = str(ict.get("zone", ""))
            sweep = str(ict.get("sweep", "NONE"))
            fvg = str(ict.get("fvg", "NONE"))
            ob = str(ict.get("ob", "NONE"))
            struct = str(ict.get("structure", "NONE"))

            if zone == "DISCOUNT":
                call_pts += 1.0
            elif zone == "PREMIUM":
                put_pts += 1.0

            for item_val, weight, label in [
                (sweep, 2.2, "💧 سحب سيولة"),
                (ob, 1.8, "🧱 أوردر بلوك"),
                (fvg, 1.5, "⚡ فجوة FVG"),
                (struct, 1.5, "🏛️ هيكل السوق"),
            ]:
                if item_val != "NONE":
                    if "BULL" in item_val:
                        call_pts += weight
                        notes.append(f"{label} صاعد ({item_val})")
                    elif "BEAR" in item_val:
                        put_pts += weight
                        notes.append(f"{label} هابط ({item_val})")
        except Exception:
            pass

        # 4. بروفايل الحجم ودلتا السيولة
        try:
            vp = self.analyze_volume_profile_full()
            poc = float(vp.get("poc", curr))
            buy_pct = float(vp.get("buy_pct", 50.0))
            mfi = float(vp.get("mfi", 50.0))

            if curr > poc and buy_pct >= 53:
                call_pts += 1.5
                notes.append(f"📊 فوق POC ({poc}) بسيولة شراء {buy_pct}%")
            elif curr < poc and buy_pct <= 47:
                put_pts += 1.5
                notes.append(f"📊 تحت POC ({poc}) بضغط بيع {100 - buy_pct:.1f}%")

            if mfi >= 78:
                put_pts += 1.2
                notes.append(f"⚠️ تشبع شرائي MFI ({mfi})")
            elif mfi <= 22:
                call_pts += 1.2
                notes.append(f"💎 تشبع بيعي MFI ({mfi})")
        except Exception:
            pass

        try:
            ict_chk = self.analyze_ict_smc_full()
            vp_chk = self.analyze_volume_profile_full()
            st_chk = str(ict_chk.get("structure", ""))
            bp_chk = float(vp_chk.get("buy_pct", 50.0))
            poc_chk = float(vp_chk.get("poc", curr))
            if "BULL" in st_chk and bp_chk >= 68 and curr > poc_chk:
                put_pts *= 0.4
            elif "BEAR" in st_chk and bp_chk <= 32 and curr < poc_chk:
                call_pts *= 0.4
        except Exception:
            pass

        total = call_pts + put_pts
        diff = abs(call_pts - put_pts)
        raw_conf = int(round(50 + (diff / max(total, 0.1)) * 48))
        if total < 2.5 or diff < 1.8 or raw_conf < 68:
            sig = "WAIT"
            conf = min(65, raw_conf)
        elif call_pts > put_pts:
            sig = "CALL"
            conf = min(96, raw_conf)
        else:
            sig = "PUT"
            conf = min(96, raw_conf)

        if not notes:
            notes.append("⚖️ توازن في السيولة والمؤشرات (انتظار تأكيد الاتجاه)")

        return {
            "signal": sig,
            "confidence": conf,
            "notes": notes,
        }
