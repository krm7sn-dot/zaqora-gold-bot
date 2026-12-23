import datetime
import logging
from gold_bot.config import current_engine_environment, engine_env_get, parse_bool, gold_signals_only_enabled
from gold_bot.signal_tracker import DB_PATH, fetch_stats_snapshot, record_signal, start_tracker, shutdown_tracker
from gold_bot.safety import SafetyGate
from gold_bot.market_data_provider import fetch_preferred_gold_candles
from gold_bot.market_data import DATA_PROVIDER_MISMATCH, same_candle_provider
from gold_bot.lifecycle import cancel_and_wait
from gold_bot.persistence import SignalPersistenceError
from gold_bot.atomic_json import atomic_write_json
from gold_bot.health import build_health_snapshot, format_health_report
from gold_bot.telegram_outbox import (
    persist_signal_and_dispatch, persist_signal_deliveries_and_dispatch,
    telegram_message, run_outbox_worker,
)
from gold_bot.risk_engine import (
    check_candle_freshness, evaluate_daily_risk, format_daily_risk_report,
    validate_risk_config, validate_signal_performance_config,
    evaluate_signal_performance_risk, format_signal_performance_report,
    execution_commission_status,
)
from gold_bot.ai_validator import analyze_market_with_gemini
from gold_bot.market_intelligence import build_market_snapshot
from gold_bot import news_filter as gold_news_filter
from gold_bot import news_radar as gold_news_radar
from telegram import ReplyKeyboardMarkup
import os
import json
import time
import random
import tempfile
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
from gold_bot.pro_analyzer import MegaMarketAnalyzer
from gold_bot.gold_ultra_engine import GoldUltraEngine
from gold_bot.market_session import (
    is_rollover_window,
    is_weekend_market_closure,
)
from gold_bot.news_filter import check_gold_news_status, build_full_news_digest, get_zaqora_exclusive_calendar, get_breaking_gold_news

_BG_TASKS = set()
_AUTO_SCANNER_TASK = None
_OUTBOX_TASK = None

def bg(fn, *args):
    # تشغيل دالة ثقيلة بالخلفية دون تأخير إرسال الإشارة، مع الاحتفاظ بمرجع المهمة
    import asyncio as _aio, logging as _lg
    t = _aio.create_task(_aio.to_thread(fn, *args))
    _BG_TASKS.add(t)
    def _done(x):
        _BG_TASKS.discard(x)
        if not x.cancelled() and x.exception():
            _lg.error("background task failed (%s)", type(x.exception()).__name__)
    t.add_done_callback(_done)

def _gold_setting(key: str, default: str = "") -> str:
    """Read the active Gold runtime scope; never retain environment snapshots."""
    return engine_env_get(key, default, current_engine_environment("gold"))


def _gold_flag(key: str, default: str = "0") -> bool:
    return _gold_setting(key, default).strip().lower() in {"1", "true", "yes", "on"}


def _admin_commands_only() -> bool:
    return parse_bool(_gold_setting("ADMIN_COMMANDS_ONLY", "0"), name="ADMIN_COMMANDS_ONLY", default=False)


def _telegram_polling_only() -> bool:
    return _gold_flag("TELEGRAM_POLLING_ONLY")


def _gold_signals_only_enabled() -> bool:
    return gold_signals_only_enabled(current_engine_environment("gold"))


def _latest_signal_decision() -> str:
    cached = [
        entry for entry in _CACHE.values()
        if isinstance(entry, tuple) and len(entry) >= 2
    ]
    if not cached:
        return "NOT_GENERATED"
    latest = max(cached, key=lambda entry: entry[0])
    return latest[1] if latest[1] in {"CALL", "PUT", "WAIT"} else "NOT_GENERATED"


def _auto_scanner_enabled() -> bool:
    return _gold_flag("GOLD_AUTO_SCANNER_ENABLED") and not _admin_commands_only()


def _broadcast_enabled() -> bool:
    return _gold_flag("GOLD_BROADCAST_ENABLED") and not _admin_commands_only()


def _admin_id() -> int | None:
    value = _gold_setting("ADMIN_ID", "").strip()
    return int(value) if value.isdigit() else None


def is_admin(update: Update) -> bool:
    admin_id = _admin_id()
    return bool(admin_id and update.effective_user and update.effective_user.id == admin_id)


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
RUNTIME_DIR = os.path.abspath(_gold_setting("GOLD_RUNTIME_DATA_DIR", "").strip() or PROJECT_DIR)
STICKERS_PATH = os.path.join(RUNTIME_DIR, "stickers.json")
SUBS_PATH = os.path.join(RUNTIME_DIR, "subscribers.json")


def _ensure_runtime_directory() -> None:
    os.makedirs(RUNTIME_DIR, mode=0o700, exist_ok=True)
    if os.name == "posix" and os.path.abspath(RUNTIME_DIR) != os.path.abspath(PROJECT_DIR):
        os.chmod(RUNTIME_DIR, 0o700)


STICKERS = {}

def _atomic_write_json(path: str, data) -> None:
    """Write private JSON atomically with per-destination writer serialization."""
    _ensure_runtime_directory()
    atomic_write_json(path, data)

if os.path.exists(STICKERS_PATH):
    try:
        with open(STICKERS_PATH, "r", encoding="utf-8") as f:
            loaded_stickers = json.load(f)
            STICKERS = loaded_stickers if isinstance(loaded_stickers, dict) else {}
    except (OSError, json.JSONDecodeError):
        logging.exception("Could not read stickers.json; using empty defaults")

def pick_sticker(sig: str):
    sig_u = sig.upper()
    for k, v in STICKERS.items():
        if sig_u in k.upper():
            if isinstance(v, str):
                return v
            if isinstance(v, list) and v:
                c = random.choice(v)
                return c.get("sticker") or c.get("file_id") if isinstance(c, dict) else c
            if isinstance(v, dict):
                return v.get("sticker") or v.get("file_id") or v.get("id")
    return None

_CACHE = {}
_HTF_CACHE = {}




def _signals_only_report(
    report: str, direction: str, performance: dict | None = None
) -> str:
    """Render signal decision separately from execution eligibility."""
    report = report.replace(
        "🎯 القرار الموحد:",
        "المرشح الأولي قبل Signal Performance Guard:",
    ).replace(
        "📌 الإشارة:",
        "المرشح الأولي قبل Signal Performance Guard:",
    )
    if performance is not None and "Signal Performance Proxy" not in report:
        report += format_signal_performance_report(performance, "Zaqora Gold")

    status_marker = "\n\nSignal decision:"
    status_start = report.find(status_marker)
    if status_start >= 0:
        status_tail = report[status_start + len(status_marker):]
        end_markers = (
            "spread and commission not deducted.",
            "Signal performance costs: spread included / commission excluded",
        )
        matches = [
            (status_tail.find(marker), marker)
            for marker in end_markers
            if status_tail.find(marker) >= 0
        ]
        if matches:
            marker_pos, marker = min(matches, key=lambda item: item[0])
            advisory = status_tail[marker_pos + len(marker):].lstrip("\r\n")
            report = report[:status_start]
            if advisory:
                report += "\n\n" + advisory

    report += (
        f"\n\nSignal decision: {direction}\n"
        "Mode: SIGNALS ONLY\n"
        "Execution eligibility: NOT_APPLICABLE\n"
        "Performance basis: gross signal price movement only; "
        "spread and commission not deducted."
    )
    return report

def _apply_gold_risk(direction: str, report: str) -> tuple[str, str]:
    if _gold_signals_only_enabled():
        if direction not in ("CALL", "PUT"):
            return direction, _signals_only_report(report, direction)
        performance = evaluate_signal_performance_risk(
            DB_PATH,
            ("Zaqora Gold", "Zaqora", "Zaqora_Radar"),
            required_symbols=("XAU/USD",),
        )
        if not performance["allowed"]:
            blocked_report = (
                report + "\n\n⛔ Signal performance risk blocked: "
                + performance["reason"]
            )
            return "WAIT", _signals_only_report(
                blocked_report, "WAIT", performance
            )
        return direction, _signals_only_report(report, direction, performance)

    if direction not in ("CALL", "PUT"):
        return direction, report
    config_valid, config_reason = validate_risk_config(("XAU/USD",))
    if not config_valid:
        return "WAIT", report + "\n\n⛔ RISK_CONFIG_INVALID: " + config_reason
    risk = evaluate_daily_risk(DB_PATH, ("Zaqora Gold", "Zaqora", "Zaqora_Radar"), required_symbols=("XAU/USD",))
    if not risk["allowed"]:
        return "WAIT", report + "\n\n⛔ Zaqora Gold — حظر المخاطر: " + risk["reason"]
    if "Zaqora Gold — ملخص المخاطر اليومي" not in report:
        report += format_daily_risk_report(risk, "Zaqora Gold")
    return direction, report
def load_subs() -> set:
    try:
        if not os.path.exists(SUBS_PATH):
            return set()
        with open(SUBS_PATH, encoding="utf-8") as f:
            return {int(item) for item in json.load(f) if str(item).isdigit()}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        logging.exception("Could not load subscribers; starting with an empty list")
        return set()
def save_subs(s: set) -> None:
    try:
        _atomic_write_json(SUBS_PATH, sorted(int(x) for x in s))
    except OSError:
        logging.exception("Could not save subscribers")
SUBSCRIBERS = load_subs()
LAST_NEWS_ALERT = {"key": "", "morning_day": ""}

LAST_ALERT_SIG = {"sig": "WAIT", "ts": 0.0}

TF_CONFIG = {
    "1m":    ("1min", "🕯️ 1m", "4h", 15),
    "5m":    ("5min", "🕯️ 5m", "4h", 30),
    "15m":   ("15min", "🕯️ 15m", "4h", 45),
    "30m":   ("30min", "🕯️ 30m", "4h", 60),
    "1h":    ("1h", "🕯️ 1H", "1day", 120),
    "4h":    ("4h", "🕯️ 4H", "1day", 300),
    "1d":    ("1day", "📅 1D", "1week", 600),
    "1w":    ("1week", "📆 1W", "1month", 1800),
    "1M":    ("1month", "🗓️ 1M", "1month", 3600),
}

def fetch_gold_candles(
    interval: str,
    outputsize: int = 70,
    *,
    minimum_candles: int = 10,
) -> list[dict]:
    """Fetch a complete validated set from cTrader first, then Twelve Data."""
    return fetch_preferred_gold_candles(
        interval,
        outputsize,
        environ=current_engine_environment("gold"),
        admin_commands_only=_admin_commands_only(),
        minimum_candles=minimum_candles,
    )

def get_htf_gold(
    htf_interval: str,
    now: float,
    *,
    minimum_candles: int = 6,
) -> list[dict]:
    if not htf_interval:
        return []
    cached = _HTF_CACHE.get(htf_interval)
    if (
        cached
        and (now - cached["ts"]) < 1800
        and len(cached.get("candles", [])) >= minimum_candles
    ):
        return cached["candles"]

    candles = fetch_gold_candles(
        htf_interval, 60, minimum_candles=minimum_candles
    )
    if len(candles) >= minimum_candles:
        _HTF_CACHE[htf_interval] = {"ts": now, "candles": candles}
        return candles

    # Never reuse a cached short series to satisfy a stronger confirmation
    # requirement. The caller will fail closed and return WAIT.
    if cached and len(cached.get("candles", [])) >= minimum_candles:
        return cached["candles"]
    return []

def check_gold_psych_level(price: float) -> str:
    mod_10 = price % 10.0
    if mod_10 <= 1.2 or mod_10 >= 8.8:
        nearest = round(price / 10.0) * 10
        return f"⚠️ قرب مستوى نفسي قوي ({nearest:.2f})"
    mod_5 = price % 5.0
    if mod_5 <= 0.8 or mod_5 >= 4.2:
        nearest = round(price / 5.0) * 5
        return f"📍 قرب مستوى نفسي فرعي ({nearest:.2f})"
    return "✅ بعيد عن المستويات النفسية (مساحة حركة مفتوحة)"

def _gold_scalp_session_block_reason(now=None):
    """Return a block reason for scalp mode during existing UTC closures."""
    current = now or datetime.datetime.now(datetime.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.timezone.utc)
    current = current.astimezone(datetime.timezone.utc)

    if is_rollover_window(current):
        return "⛔ تم إيقاف سكالبينغ الذهب خلال فترة Rollover."
    if is_weekend_market_closure(current):
        return "⛔ تم إيقاف سكالبينغ الذهب خلال إغلاق السوق الأسبوعي."
    return None


def analyze_gold(mode: str, context_out=None) -> tuple[str, str]:
    if _admin_commands_only():
        return "WAIT", "وضع الإدارة فقط مفعّل؛ تحليل السوق والإشارات محظوران."
    mode = mode if mode == "1M" else mode.lower()
    if mode == "scalp":
        session_block = _gold_scalp_session_block_reason()
        if session_block:
            return "WAIT", session_block

    now = time.monotonic()
    ttl = 45 if mode == "multi" else TF_CONFIG.get(mode, ("5min", "5m", "4h", 30))[3]
    if mode in _CACHE and (now - _CACHE[mode][0]) < ttl:
        cached_sig, cached_report = _CACHE[mode][1], _CACHE[mode][2]
        if cached_sig not in ("CALL", "PUT"):
            return cached_sig, cached_report
        # Re-fetch directional cache entries to re-check freshness and daily risk.

    if mode == "multi":
        h4_candles = get_htf_gold("4h", now)
        d1_candles = get_htf_gold("1day", now)
        c_5m = fetch_gold_candles("5min", 70, minimum_candles=62)
        c_15m = fetch_gold_candles("15min", 70, minimum_candles=62)
        c_1h = fetch_gold_candles("1h", 70, minimum_candles=62)
        if not c_5m or not c_15m or not c_1h:
            return "WAIT", "تعذر جلب بيانات الفريمات المتعددة للذهب حالياً."
        for frame, frame_tf in ((c_5m, "5min"), (c_15m, "15min"), (c_1h, "1h")):
            fresh, reason = check_candle_freshness(frame, frame_tf)
            if not fresh:
                return "WAIT", "⛔ Zaqora Gold: " + reason
        if not h4_candles or not d1_candles:
            return "WAIT", "بيانات H4 أو D1 غير متاحة؛ تم إيقاف التحليل المتعدد لتجنب إشارة غير موثوقة."
        if not same_candle_provider(c_5m, c_15m, c_1h, h4_candles, d1_candles):
            _HTF_CACHE.pop("4h", None)
            _HTF_CACHE.pop("1day", None)
            return "WAIT", f"⛔ {DATA_PROVIDER_MISMATCH}: مصادر بيانات الفريمات غير متطابقة؛ تم إيقاف الإشارة حتى تتطابق جميع المصادر."
        for frame, frame_tf in ((h4_candles, "4h"), (d1_candles, "1day")):
            fresh, reason = check_candle_freshness(frame, frame_tf)
            if not fresh:
                return "WAIT", "⛔ Zaqora Gold: " + reason

        e5 = GoldUltraEngine(c_5m, h4_candles, candles_are_closed=True).evaluate_gold()
        e15 = GoldUltraEngine(c_15m, h4_candles, candles_are_closed=True).evaluate_gold()
        e1h = GoldUltraEngine(c_1h, d1_candles, candles_are_closed=True).evaluate_gold()

        signals = [e5["signal"], e15["signal"], e1h["signal"]]
        price = float(c_5m[-1]["close"])
        psych = check_gold_psych_level(price)

        if signals.count("CALL") >= 2 and "PUT" not in signals:
            final_sig = "CALL"
        elif signals.count("PUT") >= 2 and "CALL" not in signals:
            final_sig = "PUT"
        else:
            final_sig = "WAIT"

        report = (
            f"🏆 **Zaqora Gold | تقرير الذهب الشامل (XAU/USD)**\n"
            f"💰 السعر الحالي: `{price:.2f}`\n"
            f"{psych}\n\n"
            f"• فريم 5m: **{e5['signal']}** ({e5['confidence']}%)\n"
            f"• فريم 15m: **{e15['signal']}** ({e15['confidence']}%)\n"
            f"• فريم 1H: **{e1h['signal']}** ({e1h['confidence']}%)\n"
            f"• {e1h['notes'][1] if len(e1h['notes']) > 1 else ''}\n\n"
            f"🎯 القرار الموحد: **{final_sig}**"
        )
        final_sig, report = _apply_gold_risk(final_sig, report)
        if context_out is not None and final_sig in ("CALL", "PUT"):
            context_out.update({
                "timeframe": "5min",
                "ltf": c_5m,
                "htf": h4_candles,
                "htf_timeframe": "4h",
            })
        _CACHE[mode] = (now, final_sig, report)
        return final_sig, report

    api_tf, label, htf_ref, _ = TF_CONFIG.get(mode, ("5min", "5m", "4h", 30))
    candles = fetch_gold_candles(api_tf, 70, minimum_candles=62)
    if not candles:
        return "WAIT", f"تعذر جلب بيانات فريم {label} حالياً، حاول بعد لحظات."
    fresh, freshness_reason = check_candle_freshness(candles, api_tf)
    if not fresh:
        return "WAIT", "⛔ Zaqora Gold: " + freshness_reason

    price = float(candles[-1]["close"])
    psych = check_gold_psych_level(price)

    htf_candles = []
    if mode == "scalp":
        # Gold scalping still requires an independently fetched, fresh H4
        # confirmation; never substitute the execution timeframe for H4.
        htf_candles = get_htf_gold("4h", now, minimum_candles=20)
        if not isinstance(htf_candles, list) or len(htf_candles) < 20:
            return "WAIT", "بيانات H4 غير متاحة أو غير كافية (يلزم 20 شمعة على الأقل)؛ تم إيقاف سكالبينغ الذهب."
        fresh, freshness_reason = check_candle_freshness(htf_candles, "4h")
        if not fresh:
            return "WAIT", "⛔ Zaqora Gold: " + freshness_reason
        if not same_candle_provider(candles, htf_candles):
            _HTF_CACHE.pop("4h", None)
            return "WAIT", f"⛔ {DATA_PROVIDER_MISMATCH}: مصدر بيانات فريم التحليل وH4 غير متطابق؛ تم إيقاف الإشارة."

        analyzer = MegaMarketAnalyzer(candles, htf_candles, candles_are_closed=True)
        h4_bias, h4_reason = analyzer.analyze_h4_trend()
        res = analyzer.generate_scalping_signal()
        sig, conf, reasons_list = res["signal"], res["confidence"], res["reasons"]
        h4_aligned = (
            (sig == "CALL" and h4_bias.startswith("BULLISH"))
            or (sig == "PUT" and h4_bias.startswith("BEARISH"))
        )
        if sig in ("CALL", "PUT") and not h4_aligned:
            sig, conf = "WAIT", 0
            reasons_list = reasons_list[:]
            reasons_list.extend([
                "⛔ تم إلغاء سكالبينغ الذهب: اتجاه H4 غير مؤكد أو معاكس.",
                h4_reason,
            ])
        elif sig in ("CALL", "PUT"):
            reasons_list = reasons_list[:]
            reasons_list.append(f"تأكيد H4: {h4_reason}")
    else:
        htf_candles = get_htf_gold(htf_ref, now)
        if not htf_candles:
            return "WAIT", f"بيانات الفريم الأعلى ({htf_ref}) غير متاحة؛ تعذر تأكيد الإشارة."
        fresh, freshness_reason = check_candle_freshness(htf_candles, htf_ref)
        if not fresh:
            return "WAIT", "⛔ Zaqora Gold: " + freshness_reason
        if not same_candle_provider(candles, htf_candles):
            _HTF_CACHE.pop(htf_ref, None)
            return "WAIT", f"⛔ {DATA_PROVIDER_MISMATCH}: مصدر بيانات فريم التحليل والفريم الأعلى غير متطابق؛ تم إيقاف الإشارة."
        eng = GoldUltraEngine(candles, htf_candles, candles_are_closed=True).evaluate_gold()
        sig, conf, reasons_list = eng["signal"], eng["confidence"], eng["notes"]

    reasons_str = "\n".join(reasons_list[:5])
    report = (
        f"🥇 **Zaqora Gold | تحليل الذهب XAU/USD ({label})**\n"
        f"💰 السعر الحالي: `{price:.2f}` | القوة: **{conf}%**\n"
        f"{psych}\n\n"
        f"{reasons_str}\n\n"
        f"📌 الإشارة: **{sig}**"
    )
    sig, report = _apply_gold_risk(sig, report)
    if context_out is not None and sig in ("CALL", "PUT"):
        context_out.update({
            "timeframe": api_tf,
            "ltf": candles,
            "htf": htf_candles,
            "htf_timeframe": "4h" if mode == "scalp" else htf_ref,
        })
    _CACHE[mode] = (now, sig, report)
    return sig, report


def _run_gold_market_ai(mode, signal, report, context):
    """Read-only shadow analysis using fresh local caches only."""
    if _admin_commands_only():
        return None
    if signal not in ("CALL", "PUT") or not isinstance(context, dict):
        return None

    try:
        now_wall = time.time()
        radar_cache = getattr(gold_news_radar, "_CACHE", {})
        headlines = []
        if isinstance(radar_cache, dict):
            age = now_wall - float(radar_cache.get("ts", 0) or 0)
            cached = radar_cache.get("headlines", [])
            if 0 <= age < 180 and isinstance(cached, list):
                headlines = cached[:8]

        calendar_cache = getattr(gold_news_filter, "_CALENDAR_CACHE", {})
        events = []
        if isinstance(calendar_cache, dict):
            age = time.monotonic() - float(calendar_cache.get("ts", 0) or 0)
            cached = calendar_cache.get("events", [])
            if 0 <= age < 1800 and isinstance(cached, list):
                events = cached[:30]

        snapshot = build_market_snapshot(
            symbol="XAU/USD",
            timeframe=context.get("timeframe", mode),
            signal=signal,
            technical_report=report,
            ltf_candles=context.get("ltf"),
            htf_candles=context.get("htf"),
            htf_timeframe=context.get("htf_timeframe", "4h"),
            headlines=headlines,
            calendar_events=events,
        )
        if not isinstance(snapshot, dict):
            return None
        analysis_tf = context.get("timeframe", mode)
        analysis = analyze_market_with_gemini("XAU/USD", analysis_tf, signal, snapshot)
        result = dict(analysis) if isinstance(analysis, dict) else {}
        result["trading_methodologies"] = snapshot.get("trading_methodologies", {})
        result["news_headlines"] = snapshot.get("news_headlines", [])
        result["economic_events"] = snapshot.get("economic_events", [])
        return result if any(result.values()) else None
    except Exception as exc:
        logging.warning("Gold shadow market analysis unavailable (%s)", type(exc).__name__)
        return None


def _append_gold_ai_report(report, analysis):
    if not isinstance(analysis, dict):
        return report
    lines = []
    if "market_regime" in analysis:
        lines.extend([
            "🧠 تحليل Gemini — وضع المراقبة فقط",
            f"• حالة السوق: {analysis.get('market_regime', 'unclear')}",
            f"• الميل التحليلي: {analysis.get('directional_bias', 'neutral')}",
            f"• تقييم الإشارة الحالية: {analysis.get('signal_assessment', 'uncertain')}",
            f"• الثقة التحليلية: {analysis.get('confidence', 0)}% (ليست احتمال ربح)",
            f"• مخاطر الأحداث: {analysis.get('event_risk', 'unknown')}",
            f"• الملخص: {analysis.get('summary', '')}",
        ])
    methodology = analysis.get("trading_methodologies", {})
    methods = methodology.get("methods", {}) if isinstance(methodology, dict) else {}
    labels = {
        "price_action": "حركة السعر", "ict_smc": "ICT / SMC",
        "wyckoff": "وايكوف", "trend_momentum": "الاتجاه والزخم",
        "volume_profile": "ملف الحجم",
    }
    if isinstance(methods, dict) and methods:
        lines.extend(["", "📚 المدارس التحليلية الخمس — قراءة وصفية"])
        for key, label in labels.items():
            value = methods.get(key)
            if isinstance(value, str) and value:
                lines.append(f"• {label}: {value}")
        disclaimer = methodology.get("disclaimer")
        if isinstance(disclaimer, str) and disclaimer:
            lines.append(f"تنبيه: {disclaimer}")
    headlines = analysis.get("news_headlines", [])
    if isinstance(headlines, list) and headlines:
        lines.extend(["", "📰 الأخبار الحديثة (عناوين فقط)"])
        for item in headlines[:3]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "")[:180]
            source = str(item.get("source") or "مصدر غير محدد")[:80]
            age = item.get("age_seconds")
            age_text = f" — قبل {max(0, int(age)) // 60} دقيقة" if isinstance(age, (int, float)) else ""
            topic = str(item.get("topic") or "markets")[:24]
            published = str(item.get("published_at_baghdad") or "")[:25]
            time_text = f" — بغداد {published}" if published else ""
            lines.append(f"• {title} [{source} | {topic}]{age_text}{time_text}")
    events = analysis.get("economic_events", [])
    if isinstance(events, list) and events:
        lines.extend(["", "🗓️ التقويم الاقتصادي — توقيت بغداد"])
        for item in events[:3]:
            if isinstance(item, dict):
                lines.append(
                    f"• {item.get('currency', '')} | {item.get('impact', '')} | "
                    f"{item.get('title', '')[:100]} | {item.get('timestamp_baghdad', '')}"
                )
    return report if not lines else report + "\n\n" + "\n".join(lines)




def main_menu(chat_id: int = 0):
    radar_on = chat_id in SUBSCRIBERS
    if not _auto_scanner_enabled():
        radar_label = "🔒 الرادار التلقائي: معطل من الإعدادات"
    elif not _broadcast_enabled():
        radar_label = "🛡️ الرادار يعمل بصمت؛ البث معطل"
    else:
        radar_label = "🔔 الرادار التلقائي: شغّال ✅" if radar_on else "🔕 الرادار التلقائي: متوقف (اضغط للتفعيل)"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("1m", callback_data="gold_1m"),
            InlineKeyboardButton("5m", callback_data="gold_5m"),
            InlineKeyboardButton("15m", callback_data="gold_15m"),
        ],
        [
            InlineKeyboardButton("30m", callback_data="gold_30m"),
            InlineKeyboardButton("1H", callback_data="gold_1h"),
            InlineKeyboardButton("4H", callback_data="gold_4h"),
        ],
        [
            InlineKeyboardButton("1D", callback_data="gold_1d"),
            InlineKeyboardButton("1W", callback_data="gold_1w"),
            InlineKeyboardButton("1M", callback_data="gold_1M"),
        ],
        [InlineKeyboardButton("📊 تقرير الذهب الشامل (Multi-TF)", callback_data="gold_multi")],
        [InlineKeyboardButton("📰 غرفة أخبار الذهب والبيانات (Live)", callback_data="gold_news")],
        [InlineKeyboardButton(radar_label, callback_data="toggle_radar")],
    ])

async def send_signal_with_sticker(bot, chat_id: int, sig: str, report: str):
    """Send optional visual media and always send the complete text report."""
    if str(sig).upper() in {"CALL", "PUT"}:
        raise ValueError("Directional signals must use the durable Telegram outbox")
    if _admin_commands_only():
        logging.warning("Blocked signal delivery while ADMIN_COMMANDS_ONLY is enabled.")
        return
    SafetyGate.require_telegram_send()
    img_path = os.path.join(RUNTIME_DIR, "images", f"{sig.lower()}.jpg")
    sent_media = False
    if os.path.exists(img_path):
        try:
            with open(img_path, "rb") as photo:
                await bot.send_photo(chat_id=chat_id, photo=photo, read_timeout=30, write_timeout=30)
            sent_media = True
        except Exception as exc:
            logging.warning("Could not send signal image (%s)", type(exc).__name__)
    if not sent_media:
        st_id = pick_sticker(sig)
        if st_id:
            try:
                await bot.send_sticker(chat_id=chat_id, sticker=st_id, read_timeout=30, write_timeout=30)
            except Exception as exc:
                logging.warning("Could not send signal sticker (%s)", type(exc).__name__)
    await bot.send_message(chat_id=chat_id, text=report, reply_markup=gold_reply_keyboard())

def gold_outbox_messages(chat_id: int, sig: str, report: str):
    """Serialize Gold's optional sticker and report for durable delivery."""
    messages = []
    sticker_id = pick_sticker(sig)
    if sticker_id:
        messages.append(telegram_message(chat_id, sticker=sticker_id))
    messages.append(
        telegram_message(chat_id, text=report, reply_markup=gold_reply_keyboard())
    )
    return messages

PENDING_MEDIA = {}

async def save_custom_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if _admin_commands_only():
        return
    if _telegram_polling_only() and (not update.message or not update.message.text):
        return
    if update.message and update.message.sticker:
        sid = update.message.sticker.file_id
        STICKERS["WAIT"] = sid
        _atomic_write_json(STICKERS_PATH, STICKERS)
        await update.message.reply_text("✅ تم حفظ ملصق WAIT الشفاف بنجاح!", reply_markup=gold_reply_keyboard())
        return

    if update.message and update.message.text:
        cid = update.effective_chat.id
        t = update.message.text.strip()
        if _telegram_polling_only():
            tf_buttons = {"1m", "5m", "15m", "30m", "1H", "4H", "1D", "1W", "1M"}
            if t in tf_buttons:
                await update.message.reply_text(
                    f"🧪 وضع اختبار Telegram فقط: استُقبل زر {t} بنجاح.\n"
                    "لم يتم جلب بيانات السوق أو تحليلها أو إنشاء/إرسال أي إشارة.",
                    reply_markup=gold_reply_keyboard(),
                )
            return
        if t == "📰 أخبار أربيل":
            await update.message.reply_text("📰 جاري جلب أخبار الذهب بتوقيت أربيل...", reply_markup=gold_reply_keyboard())
            try:
                digest = await asyncio.to_thread(build_full_news_digest)
                await context.bot.send_message(chat_id=cid, text=digest.replace("**", "").replace("`", ""), reply_markup=gold_reply_keyboard())
            except Exception as e:
                await context.bot.send_message(chat_id=cid, text="⚠️ تعذر جلب الأخبار حالياً. حاول بعد قليل.", reply_markup=gold_reply_keyboard())
            return
        if t == "🔔 رادار Killzones":
            if not _auto_scanner_enabled():
                await update.message.reply_text(
                    "🔒 الرادار التلقائي معطل افتراضياً. فعّل GOLD_AUTO_SCANNER_ENABLED=1 محلياً بعد إكمال الاختبارات.",
                    reply_markup=gold_reply_keyboard(),
                )
                return
            if cid in SUBSCRIBERS:
                SUBSCRIBERS.remove(cid); save_subs(SUBSCRIBERS)
                await update.message.reply_text("🔕 تم إيقاف الرادار.", reply_markup=gold_reply_keyboard())
            else:
                SUBSCRIBERS.add(cid); save_subs(SUBSCRIBERS)
                await update.message.reply_text("✅ تم تفعيل رادار Killzones!", reply_markup=gold_reply_keyboard())
            return
        tf_map = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1H": "1H", "4H": "4H", "1D": "1D", "1W": "1W", "1M": "1M"}
        if t in tf_map:
            news_chk = await asyncio.to_thread(check_gold_news_status, 20)
            if news_chk.get("danger") or not news_chk.get("available", True):
                await send_signal_with_sticker(
                    context.bot, cid, "WAIT", news_chk.get("message", "⚠️ تعذر تأكيد التقويم الاقتصادي؛ أوقفت الإشارة احترازياً")
                )
                return
            ai_context = {}
            sig, report = await asyncio.to_thread(analyze_gold, tf_map[t], ai_context)
            if sig in ("CALL", "PUT"):
                ai_result = await asyncio.to_thread(_run_gold_market_ai, tf_map[t], sig, report, ai_context)
                report = _append_gold_ai_report(report, ai_result)
                sig, report = await asyncio.to_thread(_apply_gold_risk, sig, report)
                if sig in ("CALL", "PUT"):
                    try:
                        await persist_signal_and_dispatch(
                            record_signal, str(DB_PATH), context.bot,
                            delivery_key=f"chat:{cid}",
                            messages=gold_outbox_messages(cid, sig, report),
                            record_args=(
                                "Zaqora Gold", "XAU/USD", tf_map[t],
                                sig, report, int(time.time()),
                            ),
                        )
                    except SignalPersistenceError:
                        logging.error("Gold signal persistence was not confirmed; delivery blocked.")
                        await update.message.reply_text("تعذر حفظ الإشارة بأمان؛ لم يتم إرسالها.")
                    return
            await send_signal_with_sticker(context.bot, cid, sig, report)
            return

    cid = update.effective_chat.id
    msg = update.message
    if msg.text and msg.text.strip().upper() in ("CALL", "PUT", "WAIT"):
        PENDING_MEDIA[cid] = msg.text.strip().upper()
        await msg.reply_text(f"📥 أرسل الآن الملصق أو الصورة الخاصة بإشارة **{PENDING_MEDIA[cid]}** لحفظها فوراً:", parse_mode="Markdown")
        return

    tag = (msg.caption or "").strip().upper() or PENDING_MEDIA.pop(cid, None)
    if tag not in ("CALL", "PUT", "WAIT"):
        return

    if msg.sticker:
        STICKERS[tag] = msg.sticker.file_id
        _atomic_write_json(STICKERS_PATH, STICKERS)
        await msg.reply_text(f"✅ تم حفظ ملصق **{tag}** بنجاح في Zaqora!", parse_mode="Markdown")
    elif msg.photo:
        _ensure_runtime_directory()
        images_dir = os.path.join(RUNTIME_DIR, "images")
        os.makedirs(images_dir, mode=0o700, exist_ok=True)
        if os.name == "posix":
            os.chmod(images_dir, 0o700)
        photo_file = await msg.photo[-1].get_file()
        save_path = os.path.join(RUNTIME_DIR, "images", f"{tag.lower()}.jpg")
        await photo_file.download_to_drive(save_path)
        if os.name == "posix":
            os.chmod(save_path, 0o600)
        await msg.reply_text(f"✅ تم حفظ صورة **{tag}** بنجاح في Zaqora!", parse_mode="Markdown")

async def _persist_scanner_signal_and_mark(app, signal, report, alert_text, deliveries, now):
    """Persist the radar signal and its delivery intents before suppressing retries."""
    await persist_signal_deliveries_and_dispatch(
        record_signal, str(DB_PATH), app.bot,
        deliveries=deliveries,
        record_args=(
            "Zaqora Gold", "XAU/USD", "5m",
            signal, report, int(time.time()),
        ),
    )
    LAST_ALERT_SIG["sig"] = signal
    LAST_ALERT_SIG["ts"] = now


async def auto_scanner_loop(app):
    if _admin_commands_only():
        logging.info("ADMIN_COMMANDS_ONLY enabled; Gold scanner is blocked.")
        return
    if not _auto_scanner_enabled():
        logging.info("Gold auto scanner is disabled by configuration.")
        return
    while True:
        await asyncio.sleep(120)
        if not SUBSCRIBERS:
            continue
        try:
            # 1. فلتر ساعات الذروة فقط (Killzones بتوقيت أربيل/بغداد: 10:00-13:30 و 15:30-20:30)
            baghdad_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3)))
            hm = baghdad_now.hour * 60 + baghdad_now.minute
            in_london_kz = (10 * 60) <= hm <= (13 * 60 + 30)
            in_ny_kz = (15 * 60 + 30) <= hm <= (20 * 60 + 30)
            if not (in_london_kz or in_ny_kz):
                continue

            # 2. فلتر الحماية من الأخبار الحمراء (قبل وبعد الخبر بـ 20 دقيقة)
            news_chk = await asyncio.to_thread(check_gold_news_status, 20)
            if news_chk.get("danger") or not news_chk.get("available", True):
                continue

            # 3. شرط توافق فريمين معاً (5m + 15m)
            context_5m = {}
            sig_5m, rep_5m = await asyncio.to_thread(analyze_gold, "5m", context_5m)
            if sig_5m not in ("CALL", "PUT"):
                continue
            context_15m = {}
            sig_15m, _ = await asyncio.to_thread(analyze_gold, "15m", context_15m)
            if sig_5m != sig_15m:
                continue
            if not same_candle_provider(
                context_5m.get("ltf"), context_5m.get("htf"),
                context_15m.get("ltf"), context_15m.get("htf"),
            ):
                _HTF_CACHE.pop("4h", None)
                logging.warning("%s: Gold radar skipped: 5m and 15m provider sources do not match.", DATA_PROVIDER_MISMATCH)
                continue

            now = time.monotonic()
            if sig_5m != LAST_ALERT_SIG["sig"] or (now - LAST_ALERT_SIG["ts"]) > 1500:
                sig_5m, rep_5m = _apply_gold_risk(sig_5m, rep_5m)
                if sig_5m not in ("CALL", "PUT"):
                    continue
                alert_text = "**🚨 رادار القناص (توافق 5m + 15m)**\n\n" + rep_5m
                deliveries = []
                if _broadcast_enabled():
                    for subscriber_id in sorted(SUBSCRIBERS):
                        deliveries.append((
                            f"chat:{subscriber_id}",
                            gold_outbox_messages(subscriber_id, sig_5m, alert_text),
                        ))
                else:
                    logging.info("Gold signal detected; broadcast is disabled by configuration.")

                try:
                    await _persist_scanner_signal_and_mark(
                        app, sig_5m, rep_5m, alert_text, deliveries, now
                    )
                except SignalPersistenceError:
                    logging.error("Gold radar persistence was not confirmed; signal remains retryable.")
        except Exception as e:
            logging.error("Radar loop error (%s)", type(e).__name__)


def _configure_standalone_safety() -> None:
    SafetyGate.configure_environment(current_engine_environment("gold"))


def _unified_dry_run_enabled() -> bool:
    return SafetyGate.dry_run_enabled()


async def post_init(app):
    global _AUTO_SCANNER_TASK, _OUTBOX_TASK
    if _admin_commands_only():
        logging.info("ADMIN_COMMANDS_ONLY enabled; Gold tracker, outbox, scanner, broadcast, and AI remain disabled.")
        return
    if _unified_dry_run_enabled():
        logging.info("UNIFIED_DRY_RUN enabled; Gold tracker, outbox worker, and scanner remain stopped.")
        return
    if _gold_signals_only_enabled():
        risk_valid, risk_reason = validate_signal_performance_config(("XAU/USD",))
        if not risk_valid:
            logging.error(
                "SIGNAL_PERFORMANCE_CONFIG_INVALID: %s; directional Gold signals will be blocked.",
                risk_reason,
            )
        else:
            logging.info(
                "GOLD_SIGNALS_ONLY enabled: performance uses gross signal price "
                "movement only; spread and commission are not deducted."
            )
    else:
        risk_valid, risk_reason = validate_risk_config(("XAU/USD",))
        if not risk_valid:
            logging.error("RISK_CONFIG_INVALID: %s; directional Gold signals will be blocked.", risk_reason)
    start_tracker()
    if _OUTBOX_TASK is None or _OUTBOX_TASK.done():
        _OUTBOX_TASK = asyncio.create_task(
            run_outbox_worker(str(DB_PATH), app.bot),
            name="gold-telegram-outbox",
        )
    if not _auto_scanner_enabled():
        logging.info("Gold auto scanner is disabled; no background scanner task was started.")
        return
    if _AUTO_SCANNER_TASK is not None and not _AUTO_SCANNER_TASK.done():
        return
    _AUTO_SCANNER_TASK = asyncio.create_task(
        auto_scanner_loop(app), name="gold-auto-scanner"
    )

async def post_shutdown(app):
    global _AUTO_SCANNER_TASK, _OUTBOX_TASK
    if _admin_commands_only():
        _AUTO_SCANNER_TASK = None
        _OUTBOX_TASK = None
        return
    scanner_task = _AUTO_SCANNER_TASK
    outbox_task = _OUTBOX_TASK
    _AUTO_SCANNER_TASK = None
    _OUTBOX_TASK = None
    try:
        await cancel_and_wait(
            (scanner_task, outbox_task, *_BG_TASKS),
            engine="Gold",
            timeout=15.0,
            cancel=(scanner_task, outbox_task),
        )
    finally:
        shutdown_tracker()

def gold_reply_keyboard() -> ReplyKeyboardMarkup:
    rows = [
        ["1m", "5m", "15m"],
        ["30m", "1H", "4H"],
        ["1D", "1W", "1M"],
        ["🔔 رادار Killzones"],
    ]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        if update.message:
            await update.message.reply_text("⛔ عذراً، هذا البوت خاص. الوصول محصور بالمسؤول المعتمد.")
        return
    message = update.message
    if not message:
        return
    if _admin_commands_only():
        await message.reply_text(
            "🛡️ Zaqora Gold — وضع الإدارة فقط\n"
            "الأوامر المتاحة: /start و /health و /stats\n"
            "تحليل السوق والإشارات والصور والماسح والبث وGemini متوقفة."
        )
        return
    await message.reply_text("Welcome to Zaqora Gold", reply_markup=gold_reply_keyboard())

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    query = update.callback_query
    if _admin_commands_only():
        if query:
            await query.answer("🛡️ وضع الإدارة فقط: أزرار التحليل والإشارات محظورة.")
        return
    cid = query.message.chat_id
    if _telegram_polling_only():
        await query.answer("🧪 وضع الاختبار فقط؛ التحليل والإشارات متوقفان.")
        await query.message.reply_text(
            "🧪 تم استلام ضغط الزر. لا توجد اتصالات سوق أو تحليلات أو إشارات في وضع الاختبار.",
            reply_markup=gold_reply_keyboard(),
        )
        return
    SafetyGate.require_telegram_send()

    if query.data == "gold_news":
        await query.answer("جاري جلب أخبار الذهب والتقويم الاقتصادي...")
        try:
            digest = await asyncio.to_thread(build_full_news_digest)
            clean_digest = digest.replace("**", "").replace("`", "")
            await context.bot.send_message(chat_id=cid, text=clean_digest, reply_markup=gold_reply_keyboard())
        except Exception as e:
            await context.bot.send_message(chat_id=cid, text="⚠️ تعذر جلب الأخبار حالياً. حاول بعد قليل.", reply_markup=gold_reply_keyboard())
        return

    if query.data == "toggle_radar":
        if not _auto_scanner_enabled():
            await query.answer("🔒 الرادار التلقائي معطل من الإعدادات.")
            await query.message.edit_reply_markup(reply_markup=gold_reply_keyboard())
            return
        if cid in SUBSCRIBERS:
            SUBSCRIBERS.remove(cid); save_subs(SUBSCRIBERS)
            await query.answer("تم إيقاف الرادار التلقائي")
        else:
            SUBSCRIBERS.add(cid); save_subs(SUBSCRIBERS)
            await query.answer("✅ تم تفعيل رادار الذهب التلقائي!")
        await query.message.edit_reply_markup(reply_markup=gold_reply_keyboard())
        return

    await query.answer("جاري تحليل الذهب...")
    news_chk = await asyncio.to_thread(check_gold_news_status, 20)
    if news_chk.get("danger") or not news_chk.get("available", True):
        await send_signal_with_sticker(
            context.bot, cid, "WAIT", news_chk.get("message", "⚠️ تعذر تأكيد التقويم الاقتصادي؛ أوقفت الإشارة احترازياً")
        )
        return
    mode = query.data.replace("gold_", "")
    ai_context = {}
    sig, report = await asyncio.to_thread(analyze_gold, mode, ai_context)
    if sig in ('CALL', 'PUT'):
        ai_result = await asyncio.to_thread(_run_gold_market_ai, mode, sig, report, ai_context)
        report = _append_gold_ai_report(report, ai_result)
    sig, report = await asyncio.to_thread(_apply_gold_risk, sig, report)
    if sig in ("CALL", "PUT"):
        try:
            await persist_signal_and_dispatch(
                record_signal, str(DB_PATH), context.bot,
                delivery_key=f"chat:{cid}",
                messages=gold_outbox_messages(cid, sig, report),
                record_args=(
                    "Zaqora Gold", "XAU/USD", mode,
                    sig, report, int(time.time()),
                ),
            )
        except SignalPersistenceError:
            logging.error("Gold signal persistence was not confirmed; delivery blocked.")
            await query.message.reply_text("تعذر حفظ الإشارة بأمان؛ لم يتم إرسالها.")
        return
    await send_signal_with_sticker(context.bot, cid, sig, report)


async def health_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        if update.message:
            await update.message.reply_text("⛔ هذا الأمر متاح للمسؤول المعتمد فقط.")
        return
    message = update.message
    if not message:
        return
    if _admin_commands_only():
        pass
    elif _telegram_polling_only():
        await update.message.reply_text(
            "🟢 Zaqora Gold — Telegram polling-only\n"
            "• Telegram: يعمل\n• السوق وواجهات البيانات: غير مستخدمة\n"
            "• التحليل والإشارات: محظورة في وضع الاختبار\n"
            "• الماسح التلقائي والبث: متوقفان",
            reply_markup=gold_reply_keyboard(),
        )
        return
    signals_only = _gold_signals_only_enabled()
    if signals_only:
        risk_valid, risk_reason = validate_signal_performance_config(("XAU/USD",))
    else:
        risk_valid, risk_reason = validate_risk_config(("XAU/USD",))
    worker_status = (
        "running" if _OUTBOX_TASK is not None and not _OUTBOX_TASK.done()
        else "stopped" if _OUTBOX_TASK is not None
        else "not_started"
    )
    snapshot = await asyncio.to_thread(
        build_health_snapshot,
        DB_PATH,
        mode="dry_run" if _unified_dry_run_enabled() else "live",
        worker_status=worker_status,
        risk_status="valid" if risk_valid else "invalid",
        risk_reason=risk_reason,
        signals_only=signals_only,
        signal_decision=_latest_signal_decision(),
        commission_status=(
            "NOT_REQUIRED"
            if signals_only
            else execution_commission_status(("XAU/USD",))
        ),
    )
    await message.reply_text(
        format_health_report("Zaqora Gold", snapshot)
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        if update.message:
            await update.message.reply_text("⛔ هذا الأمر متاح للمسؤول المعتمد فقط.")
        return
    message = update.message
    if not message:
        return
    grouped, last5 = fetch_stats_snapshot()

    summary = {}
    tot_w = tot_l = tot_tie = tot_p = tot_nd = 0
    for b, tf, res, cnt in grouped:
        key = f"{b} | {tf}"
        summary.setdefault(key, {"WIN": 0, "LOSS": 0, "TIE": 0, "PENDING": 0, "NO_DATA": 0})
        summary[key][res] = summary[key].get(res, 0) + cnt
        if res == "WIN": tot_w += cnt
        elif res == "LOSS": tot_l += cnt
        elif res == "TIE": tot_tie += cnt
        elif res == "PENDING": tot_p += cnt
        elif res == "NO_DATA": tot_nd += cnt

    # Win rate excludes ties; ties are displayed separately and are not losses.
    tot_decisive = tot_w + tot_l
    overall_wr = (tot_w / tot_decisive * 100.0) if tot_decisive > 0 else 0.0
    lines = [
        "📊 **إحصائيات الأداء التفصيلية (التعادل مستبعد من نسبة الفوز)**",
        "",
        f"✅ إجمالي الربح: **{tot_w}** | ❌ الخسارة: **{tot_l}** | ⚖️ التعادل: **{tot_tie}**",
        f"⏳ قيد التقييم: **{tot_p}** | ⚠️ بدون بيانات: **{tot_nd}**",
        f"🎯 نسبة الفوز: **{overall_wr:.1f}%** ({tot_w}/{tot_decisive} صفقة حاسمة)",
        "",
        "📂 الأداء حسب البوت والفريم (⚪ = أقل من 100 صفقة حاسمة):",
    ]
    if not summary:
        lines.append("• لا توجد صفقات مسجلة بعد.")
    for k, d in summary.items():
        decisive = d["WIN"] + d["LOSS"]
        wr = (d["WIN"] / decisive * 100.0) if decisive > 0 else 0.0
        flag = "🟢" if wr >= 55.6 and decisive >= 100 else ("🔴" if decisive >= 100 else "⚪")
        lines.append(f"{flag} **{k}**: {wr:.1f}% ({d['WIN']}W / {d['LOSS']}L / ⚖️{d['TIE']}T | ⏳{d['PENDING']})")

    lines.append("")
    lines.append("📌 **آخر 5 صفقات:**")
    for b, sym, tf, dr, ep, xp, r in last5:
        lines.append(f"• {sym} ({tf}) {dr}: {ep} -> {xp or '...'} [**{r}**]")

    daily_risk = evaluate_daily_risk(DB_PATH, ("Zaqora Gold", "Zaqora", "Zaqora_Radar"), required_symbols=("XAU/USD",))
    lines.append(format_daily_risk_report(daily_risk, "Zaqora Gold"))
    await message.reply_text("\n".join(lines).replace("**", ""))

async def admin_only_reject_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    if not is_admin(update):
        await message.reply_text("⛔ عذراً، الوصول محصور بالمسؤول المعتمد.")
    else:
        await message.reply_text(
            "🛡️ وضع الإدارة فقط مفعّل. الأوامر المتاحة: /start و /health و /stats."
        )


def register_handlers(app) -> None:
    """Register only the minimal command surface when admin-only mode is active."""
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("health", health_cmd))
    if _admin_commands_only():
        app.add_handler(MessageHandler(filters.COMMAND, admin_only_reject_command))
        return
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(
        ((filters.PHOTO | filters.Sticker.ALL) | filters.Sticker.ALL | (filters.TEXT & ~filters.COMMAND)),
        save_custom_media,
    ))


def main() -> None:
    _configure_standalone_safety()
    if _admin_commands_only():
        if not _unified_dry_run_enabled():
            raise SystemExit("ADMIN_COMMANDS_ONLY requires UNIFIED_DRY_RUN=1.")
    elif _telegram_polling_only() and not _unified_dry_run_enabled():
        raise SystemExit("TELEGRAM_POLLING_ONLY requires UNIFIED_DRY_RUN=1.")
    elif _unified_dry_run_enabled() and not _telegram_polling_only():
        print("UNIFIED_DRY_RUN enabled: Gold polling and workers were not started.")
        return
    if not _gold_setting("GOLD_BOT_TOKEN").strip():
        raise SystemExit("GOLD_BOT_TOKEN is missing. Set the dedicated token in gold_bot/.env.")
    if not _admin_id():
        raise SystemExit("ADMIN_ID is required; set your Telegram numeric user ID in .env.")
    if not _gold_setting("TD_API_KEY").strip() and not (_admin_commands_only() or _telegram_polling_only()):
        raise SystemExit("TD_API_KEY is missing. Copy .env.example to .env and set it.")
    app = ApplicationBuilder().token(_gold_setting("GOLD_BOT_TOKEN").strip()).connect_timeout(30).read_timeout(30).write_timeout(30).post_init(post_init).post_shutdown(post_shutdown).build()
    register_handlers(app)
    print("Zaqora Gold is running in restricted admin-only mode..." if _admin_commands_only() else "Zaqora Gold (All 9 Timeframes) is running...")
    if _admin_commands_only():
        SafetyGate.require_admin_polling(admin_commands_only=True)
    elif not _telegram_polling_only():
        SafetyGate.require_polling()
    else:
        logging.warning(
            "TELEGRAM_POLLING_ONLY enabled: Telegram polling is allowed, "
            "while market analysis, signal generation, workers, scanner, and broadcast remain disabled."
        )
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
