"""Read-only Gold risk diagnostics; follows the configured risk mode."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

from gold_bot.config import gold_signals_only_enabled, load_gold_environment
from gold_bot.risk_engine import (
    evaluate_daily_risk,
    evaluate_signal_performance_risk,
    validate_risk_config,
    validate_signal_performance_config,
)
from gold_bot.signal_tracker import DB_PATH

BOT_NAMES = ("Zaqora Gold", "Zaqora", "Zaqora_Radar")
REQUIRED_SYMBOLS = ("XAU/USD",)

PROCESS_RISK_ENV_KEYS = (
    "GOLD_SIGNALS_ONLY",
    "GOLD_RISK_COSTS_JSON",
    "RISK_COSTS_JSON",
    "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT",
    "RISK_MAX_DAILY_DRAWDOWN_PCT",
    "GOLD_SIGNAL_COSTS_JSON",
)


def _drawdown_limit(env: dict) -> float:
    """Resolve the same Gold-scoped drawdown setting as risk_engine."""
    raw = env.get("GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT")

    if raw is None:
        if env.get("ZAQORA_UNIFIED_MODE") == "1":
            raw = "2.0"
        else:
            raw = env.get("RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")

    raw = str(raw or "2.0").strip() or "2.0"
    limit = float(raw)

    if not math.isfinite(limit) or limit <= 0:
        raise ValueError("invalid Gold daily drawdown limit")

    return limit


def _history_status(report: dict) -> str:
    reason = str(report.get("reason", "")).lower()
    if "unavailable" in reason:
        return "UNAVAILABLE"
    return "READ_ONLY"


def _invalid_report(reason: str, ignored: list[str], risk_mode: str) -> dict:
    return {
        "allowed": False,
        "reason": "Risk configuration invalid; daily risk history not read.",
        "risk_config_valid": False,
        "risk_config_reason": reason,
        "risk_mode": risk_mode,
        "daily_risk_history": "NOT_READ",
        "ignored_process_overrides": ignored,
        "config_source": "Gold dotenv snapshot; process risk overrides excluded",
    }


def build_report(db_path: str | Path = DB_PATH) -> dict:
    """Validate and evaluate the Gold ledger using the local dotenv only."""
    env = load_gold_environment(environ={})

    ignored = sorted(
        key
        for key in PROCESS_RISK_ENV_KEYS
        if key in os.environ and str(os.environ[key]) != str(env.get(key, ""))
    )

    try:
        signals_only = gold_signals_only_enabled(env)
    except (TypeError, ValueError) as exc:
        return _invalid_report(
            f"invalid GOLD_SIGNALS_ONLY setting ({type(exc).__name__})",
            ignored,
            "INVALID",
        )

    risk_mode = (
        "signals_only_gross" if signals_only else "legacy_cost_adjusted"
    )

    if signals_only:
        valid, reason = validate_signal_performance_config(
            REQUIRED_SYMBOLS, environ=env
        )
    else:
        valid, reason = validate_risk_config(
            REQUIRED_SYMBOLS, environ=env
        )

    if not valid:
        return _invalid_report(reason, ignored, risk_mode)

    try:
        limit = _drawdown_limit(dict(env))
    except (TypeError, ValueError, OverflowError) as exc:
        return _invalid_report(
            f"invalid Gold daily drawdown limit ({type(exc).__name__})",
            ignored,
            risk_mode,
        )

    if signals_only:
        # Signals-only measures gross signal-price movement.
        # Spread and execution commission are intentionally not required.
        report = evaluate_signal_performance_risk(
            db_path,
            BOT_NAMES,
            max_drawdown_pct=limit,
            required_symbols=REQUIRED_SYMBOLS,
        )
        report.setdefault(
            "performance_basis", "gross_signal_price_movement_only"
        )
        report.setdefault("commission_status", "NOT_REQUIRED")
        report.setdefault("execution_eligibility", "NOT_APPLICABLE")
    else:
        # Legacy mode continues to require configured spread and commission.
        raw_costs = (
            str(env.get("GOLD_RISK_COSTS_JSON", "")).strip()
            or str(env.get("RISK_COSTS_JSON", "")).strip()
            or "{}"
        )
        report = evaluate_daily_risk(
            db_path,
            BOT_NAMES,
            max_drawdown_pct=limit,
            costs_json=raw_costs,
            required_symbols=REQUIRED_SYMBOLS,
        )

    report.update({
        "risk_mode": risk_mode,
        "risk_config_valid": True,
        "risk_config_reason": reason,
        "daily_risk_history": _history_status(report),
        "max_daily_drawdown_pct": limit,
        "ignored_process_overrides": ignored,
        "config_source": "Gold dotenv snapshot; process risk overrides excluded",
    })

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Gold risk configuration and today's ledger locally (read-only)."
    )
    parser.add_argument(
        "--db",
        default=str(DB_PATH),
        help="Gold SQLite database path",
    )
    args = parser.parse_args(argv)

    report = build_report(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("allowed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
