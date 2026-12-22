"""Local, read-only Gold risk diagnostics using the dotenv snapshot.

This command deliberately does not inherit shell-exported risk variables. It is
intended for inspecting the configured Gold risk ledger after a shell has
accidentally sourced JSON values with altered quoting. Runtime bot behavior is
unchanged and remains fail-closed on invalid explicit environment values.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from gold_bot.risk_engine import evaluate_daily_risk, validate_risk_config
from gold_bot.signal_tracker import DB_PATH
from unified_bot.config import load_engine_config

BOT_NAMES = ("Zaqora Gold", "Zaqora", "Zaqora_Radar")
REQUIRED_SYMBOLS = ("XAU/USD",)
PROCESS_RISK_ENV_KEYS = (
    "GOLD_RISK_COSTS_JSON",
    "RISK_COSTS_JSON",
    "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT",
    "RISK_MAX_DAILY_DRAWDOWN_PCT",
)


def build_report(db_path: str | Path = DB_PATH) -> dict:
    """Validate and evaluate today's Gold ledger using local dotenv only."""
    env = load_engine_config("gold", {}).values
    ignored = sorted(
        key for key in PROCESS_RISK_ENV_KEYS
        if key in os.environ and str(os.environ[key]) != str(env.get(key, ""))
    )

    valid, reason = validate_risk_config(REQUIRED_SYMBOLS, environ=env)
    if not valid:
        return {
            "allowed": False,
            "reason": "Risk configuration invalid; daily risk history not read.",
            "risk_config_valid": False,
            "risk_config_reason": reason,
            "daily_risk_history": "NOT_READ",
            "ignored_process_overrides": ignored,
            "config_source": "Gold dotenv snapshot; process risk overrides excluded",
        }

    raw_costs = (
        str(env.get("GOLD_RISK_COSTS_JSON", "")).strip()
        or str(env.get("RISK_COSTS_JSON", "")).strip()
        or "{}"
    )
    # In unified mode only the Gold-prefixed drawdown setting is authoritative.
    raw_limit = str(env.get("GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")).strip() or "2.0"
    try:
        limit = float(raw_limit)
    except (TypeError, ValueError, OverflowError):
        return {
            "allowed": False,
            "reason": "Risk configuration invalid; daily risk history not read.",
            "risk_config_valid": False,
            "risk_config_reason": "invalid Gold daily drawdown limit",
            "daily_risk_history": "NOT_READ",
            "ignored_process_overrides": ignored,
            "config_source": "Gold dotenv snapshot; process risk overrides excluded",
        }

    report = evaluate_daily_risk(
        db_path,
        BOT_NAMES,
        max_drawdown_pct=limit,
        costs_json=raw_costs,
        required_symbols=REQUIRED_SYMBOLS,
    )
    report.update({
        "risk_config_valid": True,
        "risk_config_reason": reason,
        "daily_risk_history": "READ_ONLY",
        "ignored_process_overrides": ignored,
        "config_source": "Gold dotenv snapshot; process risk overrides excluded",
    })
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Gold risk configuration and today's ledger locally (read-only)."
    )
    parser.add_argument("--db", default=str(DB_PATH), help="Gold SQLite database path")
    args = parser.parse_args(argv)
    report = build_report(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("allowed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
