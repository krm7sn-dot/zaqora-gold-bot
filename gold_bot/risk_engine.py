"""Fail-closed freshness and signal-level daily risk controls.

The daily equity curve is an equal-notional signal proxy, not broker account P&L.
It must not be represented as actual portfolio drawdown until execution fills,
position sizes, contract multipliers and broker charges are recorded.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sqlite3
from pathlib import Path

from gold_bot.config import current_engine_environment, engine_env_get
from gold_bot.market_data import candle_close_time

_ENGINE_PREFIX = "GOLD"


def _engine_setting(
    name: str, default: str = "", environ=None
) -> str:
    """Read settings from an explicit snapshot or this engine's runtime snapshot."""
    env = environ if environ is not None else current_engine_environment("gold")
    key = f"{_ENGINE_PREFIX}_{name}"
    if key in env:
        return str(env[key])
    if env.get("ZAQORA_UNIFIED_MODE") == "1":
        return default
    return engine_env_get(name, default, env)


def _risk_costs_json(environ=None) -> str:
    """Prefer Gold-scoped costs while retaining the legacy Gold env key."""
    env = environ if environ is not None else current_engine_environment("gold")
    specific = env.get("GOLD_RISK_COSTS_JSON")
    if specific is not None and str(specific).strip():
        return str(specific)
    legacy = env.get("RISK_COSTS_JSON")
    if legacy is not None and str(legacy).strip():
        return str(legacy)
    return "{}"



def _signal_costs_json(environ=None) -> str:
    """Read signal-performance costs independently from execution costs."""
    env = environ if environ is not None else current_engine_environment("gold")
    raw = env.get("GOLD_SIGNAL_COSTS_JSON")
    return str(raw) if raw is not None and str(raw).strip() else "{}"


def _execution_costs_json(environ=None) -> str:
    """Read execution-only costs without assigning defaults to missing values."""
    env = environ if environ is not None else current_engine_environment("gold")
    raw = env.get("GOLD_EXECUTION_COSTS_JSON")
    return str(raw) if raw is not None and str(raw).strip() else "{}"


def execution_commission_status(
    required_symbols: tuple[str, ...] = (), *, environ=None
) -> str:
    """Report execution commission completeness without inventing numeric costs."""
    try:
        costs = json.loads(_execution_costs_json(environ))
        if not isinstance(costs, dict):
            return "INCOMPLETE"
        for symbol in required_symbols:
            cfg = costs.get(symbol)
            commission = float(cfg["commission_bps_round_turn"])
            if not math.isfinite(commission) or commission < 0:
                return "INCOMPLETE"
    except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
        return "INCOMPLETE"
    return "CONFIGURED"


def validate_signal_performance_config(
    required_symbols: tuple[str, ...] = (), *, environ=None
) -> tuple[bool, str]:
    """Validate signal-performance risk using spread only, never execution commission."""
    try:
        limit = float(
            _engine_setting("RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0", environ)
            or "2.0"
        )
        costs = json.loads(_signal_costs_json(environ))
        if not math.isfinite(limit) or limit <= 0 or not isinstance(costs, dict):
            raise ValueError("invalid signal-performance risk configuration")
        missing = []
        for symbol in required_symbols:
            cfg = costs.get(symbol)
            try:
                spread = float(cfg["spread_price"])
                if not math.isfinite(spread) or spread < 0:
                    raise ValueError("invalid spread")
            except (KeyError, TypeError, ValueError, OverflowError):
                missing.append(symbol)
        if missing:
            return False, "missing/invalid signal spread for " + ", ".join(sorted(missing))
        return True, "signal-performance configuration valid"
    except (TypeError, ValueError, OverflowError, json.JSONDecodeError):
        return False, "invalid drawdown limit or GOLD_SIGNAL_COSTS_JSON"


def validate_risk_config(
    required_symbols: tuple[str, ...] = (), *, environ=None
) -> tuple[bool, str]:
    """Validate risk limits and broker costs before enabling directional signals.

    The optional environ argument supports isolated diagnostic snapshots without
    mutating or changing the bot's runtime environment.
    """
    try:
        limit = float(
            _engine_setting("RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0", environ)
            or "2.0"
        )
        raw = _risk_costs_json(environ)
        costs = json.loads(raw)
        if not math.isfinite(limit) or limit <= 0 or not isinstance(costs, dict):
            raise ValueError("invalid risk limit or costs object")
        missing = []
        for symbol in required_symbols:
            cfg = costs.get(symbol)
            try:
                spread = float(cfg["spread_price"])
                commission = float(cfg["commission_bps_round_turn"])
                if (
                    not math.isfinite(spread)
                    or not math.isfinite(commission)
                    or spread < 0
                    or commission < 0
                ):
                    raise ValueError("invalid costs")
            except (KeyError, TypeError, ValueError, OverflowError):
                missing.append(symbol)
        if missing:
            return False, "missing/invalid costs for " + ", ".join(sorted(missing))
        return True, "risk configuration valid"
    except (TypeError, ValueError, OverflowError, json.JSONDecodeError):
        return False, "invalid risk limit or RISK_COSTS_JSON"


BAGHDAD = dt.timezone(dt.timedelta(hours=3))
TF_SECONDS = {
    "1m": 60, "1min": 60,
    "5m": 300, "5min": 300,
    "15m": 900, "15min": 900,
    "30m": 1800, "30min": 1800,
    "1h": 3600, "1H": 3600,
    "4h": 14400, "4H": 14400,
    "1d": 86400, "1D": 86400, "1day": 86400,
    "1w": 604800, "1W": 604800, "1week": 604800,
    "1M": 2592000, "1month": 2592000,
}


def _candle_start_ts(candle: dict) -> float | None:
    if not isinstance(candle, dict):
        return None
    raw = candle.get("datetime")
    if raw in (None, ""):
        raw = candle.get("date")
    if raw in (None, ""):
        raw = candle.get("timestamp")
    if raw in (None, "") or isinstance(raw, bool):
        return None
    try:
        if isinstance(raw, (int, float)):
            stamp = float(raw)
            if not math.isfinite(stamp):
                return None
            if abs(stamp) >= 100_000_000_000:
                stamp /= 1000.0
            return stamp
        value = dt.datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=BAGHDAD)
        stamp = value.astimezone(dt.timezone.utc).timestamp()
        return stamp if math.isfinite(stamp) else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def check_candle_freshness(
    candles: list[dict],
    timeframe: str,
    now: float | None = None,
    max_age_seconds: float | None = None,
) -> tuple[bool, str]:
    """Validate every normalized candle timestamp and freshness of the last closed bar."""
    interval = TF_SECONDS.get(str(timeframe))
    if interval is None:
        return False, "Unsupported timeframe for freshness validation."
    if not isinstance(candles, list) or len(candles) < 2:
        return False, "Not enough candles to verify the last closed bar."

    try:
        current = float(
            now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp()
        )
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid reference time for candle freshness."
    if not math.isfinite(current):
        return False, "Invalid reference time for candle freshness."

    timestamps = []
    for index, candle in enumerate(candles):
        candle_ts = _candle_start_ts(candle)
        if candle_ts is None:
            return False, f"Invalid candle timestamp at index {index}."
        if candle_ts > current + 60:
            return False, f"Candle timestamp is in the future at index {index}."
        try:
            close_time = candle_close_time(
                dt.datetime.fromtimestamp(candle_ts, dt.timezone.utc),
                timeframe,
            ).timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            return False, f"Invalid candle interval at index {index}."
        if close_time > current:
            return False, f"Unclosed candle detected at index {index}."
        if timestamps and candle_ts <= timestamps[-1]:
            return False, "Candle timestamps are not strictly increasing."
        timestamps.append(candle_ts)

    age = current - timestamps[-1]
    allowed_age = float(
        max_age_seconds if max_age_seconds is not None else interval * 2 + 60
    )
    if not math.isfinite(allowed_age) or allowed_age < 0:
        return False, "Invalid maximum candle age."
    if age > allowed_age:
        return False, f"Stale market data: last closed {timeframe} candle is {int(age)}s old."
    return True, "Market data freshness OK."


def calculate_daily_risk(
    rows: list[tuple],
    costs: dict,
    max_drawdown_pct: float = 2.0,
) -> dict:
    """Calculate equal-notional signal-proxy equity, failing closed on bad rows."""
    equity = peak = 1.0
    max_drawdown = 0.0
    gross_total = spread_total = commission_total = net_total = 0.0
    unpriced = set()
    processed = 0
    rejected_rows = 0

    for row in rows:
        try:
            symbol, direction, entry, exit_price, result = row
        except (TypeError, ValueError):
            rejected_rows += 1
            continue
        try:
            entry = float(entry)
            exit_price = float(exit_price)
        except (TypeError, ValueError, OverflowError):
            rejected_rows += 1
            continue
        if (
            not math.isfinite(entry)
            or not math.isfinite(exit_price)
            or entry <= 0
            or exit_price <= 0
            or direction not in ("CALL", "PUT")
        ):
            rejected_rows += 1
            continue

        # The stored outcome must agree with the direction and entry/exit
        # prices. Inconsistent ledger rows must never improve the risk proxy.
        expected_result = (
            "TIE" if exit_price == entry
            else "WIN" if (
                (direction == "CALL" and exit_price > entry)
                or (direction == "PUT" and exit_price < entry)
            )
            else "LOSS"
        )
        if result != expected_result:
            rejected_rows += 1
            continue

        cfg = costs.get(symbol) if isinstance(costs, dict) else None
        if not isinstance(cfg, dict):
            unpriced.add(str(symbol))
            continue
        try:
            spread_price = float(cfg["spread_price"])
            commission_bps = float(cfg["commission_bps_round_turn"])
        except (KeyError, TypeError, ValueError, OverflowError):
            unpriced.add(str(symbol))
            continue
        if (
            not math.isfinite(spread_price)
            or not math.isfinite(commission_bps)
            or spread_price < 0
            or commission_bps < 0
        ):
            unpriced.add(str(symbol))
            continue

        gross = ((exit_price - entry) if direction == "CALL" else (entry - exit_price)) / entry * 100.0
        spread_pct = spread_price / entry * 100.0
        commission_pct = commission_bps / 100.0
        net = gross - spread_pct - commission_pct
        gross_total += gross
        spread_total += spread_pct
        commission_total += commission_pct
        net_total += net
        equity = max(0.0, equity + net / 100.0)
        peak = max(peak, equity)
        drawdown = (equity / peak - 1.0) * 100.0 if peak else -100.0
        max_drawdown = min(max_drawdown, drawdown)
        processed += 1

    costs_complete = not unpriced and rejected_rows == 0
    allowed = costs_complete and max_drawdown > -abs(float(max_drawdown_pct))
    reasons = []
    if unpriced:
        reasons.append("Missing/invalid cost configuration for: " + ", ".join(sorted(unpriced)))
    if rejected_rows:
        reasons.append(f"Rejected invalid risk row(s): {rejected_rows}.")
    if costs_complete and not allowed:
        reasons.append(f"Daily signal-proxy drawdown limit reached ({max_drawdown:.3f}%).")
    if not reasons:
        reasons.append("Daily risk limits OK.")
    return {
        "allowed": allowed,
        "reason": " ".join(reasons),
        "trades": processed,
        "rejected_rows": rejected_rows,
        "gross_return_pct": gross_total,
        "spread_cost_pct": spread_total,
        "commission_cost_pct": commission_total,
        "net_return_pct": net_total,
        "max_drawdown_pct": max_drawdown,
        "costs_complete": costs_complete,
        "unpriced_symbols": sorted(unpriced),
        "max_daily_drawdown_pct": abs(float(max_drawdown_pct)),
    }


def calculate_signal_performance_risk(
    rows: list[tuple],
    signal_costs: dict,
    max_drawdown_pct: float = 2.0,
    *,
    commission_status: str = "INCOMPLETE",
) -> dict:
    """Calculate a spread-only signal-performance proxy, not broker net return."""
    equity = peak = 1.0
    max_drawdown = 0.0
    gross_total = spread_total = adjusted_total = 0.0
    unpriced = set()
    processed = rejected_rows = 0

    for row in rows:
        try:
            symbol, direction, entry, exit_price, result = row
        except (TypeError, ValueError):
            rejected_rows += 1
            continue
        try:
            entry = float(entry)
            exit_price = float(exit_price)
        except (TypeError, ValueError, OverflowError):
            rejected_rows += 1
            continue
        if (
            not math.isfinite(entry)
            or not math.isfinite(exit_price)
            or entry <= 0
            or exit_price <= 0
            or direction not in ("CALL", "PUT")
        ):
            rejected_rows += 1
            continue
        expected_result = (
            "TIE" if exit_price == entry
            else "WIN" if (
                (direction == "CALL" and exit_price > entry)
                or (direction == "PUT" and exit_price < entry)
            )
            else "LOSS"
        )
        if result != expected_result:
            rejected_rows += 1
            continue
        cfg = signal_costs.get(symbol) if isinstance(signal_costs, dict) else None
        if not isinstance(cfg, dict):
            unpriced.add(str(symbol))
            continue
        try:
            spread_price = float(cfg["spread_price"])
        except (KeyError, TypeError, ValueError, OverflowError):
            unpriced.add(str(symbol))
            continue
        if not math.isfinite(spread_price) or spread_price < 0:
            unpriced.add(str(symbol))
            continue

        gross = (
            (exit_price - entry) if direction == "CALL" else (entry - exit_price)
        ) / entry * 100.0
        spread_pct = spread_price / entry * 100.0
        after_spread = gross - spread_pct
        gross_total += gross
        spread_total += spread_pct
        adjusted_total += after_spread
        equity = max(0.0, equity + after_spread / 100.0)
        peak = max(peak, equity)
        drawdown = (equity / peak - 1.0) * 100.0 if peak else -100.0
        max_drawdown = min(max_drawdown, drawdown)
        processed += 1

    costs_complete = not unpriced and rejected_rows == 0
    allowed = (
        costs_complete
        and math.isfinite(float(max_drawdown_pct))
        and float(max_drawdown_pct) > 0
        and max_drawdown > -abs(float(max_drawdown_pct))
    )
    reasons = []
    if unpriced:
        reasons.append(
            "Missing/invalid signal spread configuration for: "
            + ", ".join(sorted(unpriced))
        )
    if rejected_rows:
        reasons.append(f"Rejected invalid signal-performance row(s): {rejected_rows}.")
    if costs_complete and not allowed:
        reasons.append(
            f"Daily signal-performance drawdown limit reached ({max_drawdown:.3f}%)."
        )
    if not reasons:
        reasons.append("Daily spread-only signal-performance risk OK.")
    return {
        "allowed": allowed,
        "reason": " ".join(reasons),
        "trades": processed,
        "rejected_rows": rejected_rows,
        "gross_return_pct": gross_total,
        "spread_cost_pct": spread_total,
        "return_after_spread_pct": adjusted_total,
        "max_drawdown_pct": max_drawdown,
        "costs_complete": costs_complete,
        "unpriced_symbols": sorted(unpriced),
        "max_daily_drawdown_pct": abs(float(max_drawdown_pct)),
        "commission_status": commission_status,
        "execution_eligibility": "NOT_APPLICABLE",
        "performance_basis": "spread_included_commission_excluded_signal_proxy",
    }


def evaluate_signal_performance_risk(
    db_path: str | Path,
    bot_names: tuple[str, ...],
    now: int | None = None,
    max_drawdown_pct: float | None = None,
    signal_costs_json: str | None = None,
    required_symbols: tuple[str, ...] = (),
) -> dict:
    """Evaluate daily spread-only signal risk while keeping execution costs separate."""
    raw_costs = signal_costs_json if signal_costs_json is not None else _signal_costs_json()
    limit = 2.0
    try:
        limit = float(
            max_drawdown_pct
            if max_drawdown_pct is not None
            else (_engine_setting("RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0") or "2.0")
        )
        costs = json.loads(raw_costs)
        if not isinstance(costs, dict) or not math.isfinite(limit) or limit <= 0:
            raise ValueError("invalid signal-performance configuration")
        for symbol in required_symbols:
            cfg = costs.get(symbol)
            spread = float(cfg["spread_price"])
            if not math.isfinite(spread) or spread < 0:
                raise ValueError("invalid required signal spread")
        current = int(
            now if now is not None
            else dt.datetime.now(dt.timezone.utc).timestamp()
        )
        day_start = int(
            dt.datetime.fromtimestamp(current, dt.timezone.utc)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        if not bot_names:
            raise ValueError("bot identity is required")
        placeholders = ",".join("?" for _ in bot_names)
        uri = Path(db_path).expanduser().resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as conn:
            rows = conn.execute(
                f"""SELECT symbol, direction, entry_price, exit_price, result
                    FROM signal_events
                    WHERE event_type='SIGNAL_EVALUATED'
                      AND event_ts>=?
                      AND event_ts<?
                      AND bot IN ({placeholders})
                      AND result IN ('WIN','LOSS','TIE')
                    ORDER BY event_ts, event_id""",
                (day_start, day_start + 86400, *bot_names),
            ).fetchall()
        return calculate_signal_performance_risk(
            rows,
            costs,
            limit,
            commission_status=execution_commission_status(required_symbols),
        )
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, json.JSONDecodeError) as exc:
        return {
            "allowed": False,
            "reason": (
                f"Signal-performance risk unavailable ({type(exc).__name__}); "
                "directional signal blocked."
            ),
            "trades": 0,
            "rejected_rows": 0,
            "gross_return_pct": 0.0,
            "spread_cost_pct": 0.0,
            "return_after_spread_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "costs_complete": False,
            "unpriced_symbols": list(required_symbols),
            "max_daily_drawdown_pct": abs(limit),
            "commission_status": execution_commission_status(required_symbols),
            "execution_eligibility": "NOT_APPLICABLE",
            "performance_basis": "spread_included_commission_excluded_signal_proxy",
        }


def format_signal_performance_report(report: dict, bot_name: str) -> str:
    """Describe spread-only signal performance without implying broker net P&L."""
    return (
        f"\n\n📊 {bot_name} — Signal Performance Proxy\n"
        f"Signals evaluated: {int(report.get('trades', 0))}\n"
        f"Gross signal return: {float(report.get('gross_return_pct', 0.0)):.4f}%\n"
        f"Spread cost included: {float(report.get('spread_cost_pct', 0.0)):.4f}%\n"
        f"Return after spread only: {float(report.get('return_after_spread_pct', 0.0)):.4f}%\n"
        f"Max signal-proxy drawdown: {float(report.get('max_drawdown_pct', 0.0)):.4f}%\n"
        f"Commission status: {report.get('commission_status', 'INCOMPLETE')}\n"
        "Commission excluded — this is not broker net return.\n"
        "Execution eligibility: NOT_APPLICABLE."
    )


def evaluate_daily_risk(
    db_path: str | Path,
    bot_names: tuple[str, ...],
    now: int | None = None,
    max_drawdown_pct: float | None = None,
    costs_json: str | None = None,
    required_symbols: tuple[str, ...] = (),
) -> dict:
    """Read today's evaluated events and fail closed if the ledger is unavailable."""
    limit = 2.0
    raw_costs = costs_json if costs_json is not None else _risk_costs_json()
    try:
        limit = float(
            max_drawdown_pct
            if max_drawdown_pct is not None
            else (_engine_setting("RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0") or "2.0")
        )
        costs = json.loads(raw_costs)
        if not isinstance(costs, dict) or not math.isfinite(limit) or limit <= 0:
            raise ValueError("invalid risk configuration")
        current = int(now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp())
        day_start = int(
            dt.datetime.fromtimestamp(current, dt.timezone.utc)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        if not bot_names:
            raise ValueError("bot identity is required")
        placeholders = ",".join("?" for _ in bot_names)
        uri = Path(db_path).expanduser().resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as conn:
            rows = conn.execute(
                f"""SELECT symbol, direction, entry_price, exit_price, result
                    FROM signal_events
                    WHERE event_type='SIGNAL_EVALUATED'
                      AND event_ts>=?
                      AND event_ts<?
                      AND bot IN ({placeholders})
                      AND result IN ('WIN','LOSS','TIE')
                    ORDER BY event_ts, event_id""",
                (day_start, day_start + 86400, *bot_names),
            ).fetchall()
        report = calculate_daily_risk(rows, costs, limit)
        missing_required = []
        for symbol in required_symbols:
            cfg = costs.get(symbol) if isinstance(costs, dict) else None
            try:
                spread = float(cfg["spread_price"])
                commission = float(cfg["commission_bps_round_turn"])
                if not math.isfinite(spread) or not math.isfinite(commission) or spread < 0 or commission < 0:
                    raise ValueError("negative costs")
            except (KeyError, TypeError, ValueError):
                missing_required.append(symbol)
        if missing_required:
            report["allowed"] = False
            report["costs_complete"] = False
            report["unpriced_symbols"] = sorted(set(report["unpriced_symbols"]) | set(missing_required))
            report["reason"] = "Missing/invalid cost configuration for: " + ", ".join(sorted(missing_required))
        return report
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError, json.JSONDecodeError) as exc:
        return {
            "allowed": False,
            "reason": f"Risk data/configuration unavailable ({type(exc).__name__}); signal blocked.",
            "trades": 0,
            "rejected_rows": 0,
            "gross_return_pct": 0.0,
            "spread_cost_pct": 0.0,
            "commission_cost_pct": 0.0,
            "net_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "costs_complete": False,
            "unpriced_symbols": [],
            "max_daily_drawdown_pct": limit,
        }


def format_daily_risk_report(report: dict, bot_name: str) -> str:
    if not report.get("costs_complete") or report.get("trades", 0) == 0:
        cost_status = "غير مثبت — يلزم ضبط RISK_COSTS_JSON والتحقق من تكاليف الرموز"
    else:
        cost_status = "مكتمل حسابياً وفق إعدادات التكلفة المدخلة"
    return (
        f"\n\n📉 {bot_name} — ملخص المخاطر اليومي (UTC)\n"
        f"الصفقات المقيمة: {report.get('trades', 0)}\n"
        f"الصفوف المرفوضة: {report.get('rejected_rows', 0)}\n"
        f"العائد الإجمالي: {report.get('gross_return_pct', 0.0):.4f}%\n"
        f"تكلفة السبريد: {report.get('spread_cost_pct', 0.0):.4f}%\n"
        f"العمولات: {report.get('commission_cost_pct', 0.0):.4f}%\n"
        f"العائد بعد التكاليف: {report.get('net_return_pct', 0.0):.4f}%\n"
        f"أقصى تراجع تقديري: {report.get('max_drawdown_pct', 0.0):.4f}%\n"
        f"حالة بيانات التكاليف: {cost_status}\n"
        "تنبيه: صافي العائد محسوب وفق تكاليف سوقية قياسية تقديرية لحساب Standard، وليس تكلفة مؤكدة لكل وسيط.\n"
        "قد تختلف التكاليف الفعلية حسب الوسيط ونوع الحساب والسيولة، ولا تشمل هذه التقديرات الانزلاق السعري أو التبييت.\n"
        "هذا قياس إشارات متساوية الحجم، وليس P&L لحساب وسيط أو سجل تنفيذ فعلي."
    )
