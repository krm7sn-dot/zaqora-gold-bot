"""Privacy-safe operational health snapshots for the standalone bots."""
from __future__ import annotations

import sqlite3
from contextlib import closing
import time
from pathlib import Path
from typing import Any


def build_health_snapshot(
    db_path: str | Path,
    *,
    mode: str,
    worker_status: str,
    risk_status: str = "unknown",
    risk_reason: str = "",
    now: int | None = None,
    signals_only: bool = False,
    signal_decision: str = "",
    commission_status: str = "INCOMPLETE",
) -> dict[str, Any]:
    """Return only aggregate health data; never include IDs, payloads, or errors."""
    timestamp = int(time.time()) if now is None else int(now)
    snapshot: dict[str, Any] = {
        "mode": mode if mode in {"live", "dry_run", "unknown"} else "unknown",
        "database": "error",
        "outbox": "not_initialized",
        "pending": 0,
        "inflight": 0,
        "delivered": 0,
        "dead": 0,
        "oldest_queued_age_seconds": None,
        "worker": worker_status if worker_status in {"running", "stopped", "not_started", "unknown"} else "unknown",
        "risk_config": risk_status if risk_status in {"valid", "invalid", "unknown"} else "unknown",
        "risk_reason": " ".join(str(risk_reason).split())[:180] if risk_status == "invalid" else "",
    }
    if signals_only:
        snapshot.update({
            "signals_only": True,
            "signal_decision": (
                signal_decision
                if signal_decision in {"CALL", "PUT", "WAIT"}
                else "NOT_GENERATED"
            ),
            "execution_eligibility": "NOT_APPLICABLE",
            "commission_status": (
                commission_status
                if commission_status in {"CONFIGURED", "INCOMPLETE"}
                else "INCOMPLETE"
            ),
            "signal_performance_costs": "spread included / commission excluded",
        })
    try:
        path = Path(db_path).expanduser()
        with closing(sqlite3.connect(str(path), timeout=5)) as conn:
            conn.execute("PRAGMA busy_timeout=5000")
            check = conn.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                return snapshot
            snapshot["database"] = "ok"
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_outbox'"
            ).fetchone()
            if table is None:
                return snapshot
            rows = conn.execute(
                "SELECT state, COUNT(*) FROM delivery_outbox GROUP BY state"
            ).fetchall()
            counts = {str(state): int(count) for state, count in rows}
            for state in ("pending", "inflight", "delivered", "dead"):
                snapshot[state] = counts.get(state, 0)
            oldest = conn.execute(
                "SELECT MIN(created_at) FROM delivery_outbox WHERE state IN ('pending', 'inflight')"
            ).fetchone()
            if oldest and oldest[0] is not None:
                snapshot["oldest_queued_age_seconds"] = max(
                    0, timestamp - int(oldest[0])
                )
            snapshot["outbox"] = "ok"
    except (OSError, sqlite3.Error, TypeError, ValueError):
        # Keep operational output safe: exception text may contain local paths.
        pass
    return snapshot


def format_health_report(name: str, snapshot: dict[str, Any]) -> str:
    """Format a compact admin report without personal or credential data."""
    labels = {
        "ok": "سليم",
        "error": "خطأ",
        "not_initialized": "غير مهيأ بعد",
        "running": "يعمل",
        "stopped": "متوقف",
        "not_started": "لم يبدأ",
        "live": "تشغيل",
        "dry_run": "تجريبي",
        "unknown": "غير معروف",
        "valid": "صالح",
        "invalid": "غير صالح — الإشارات الاتجاهية محظورة",
    }
    age = snapshot.get("oldest_queued_age_seconds")
    risk_reason = snapshot.get("risk_reason") or ""
    age_text = "لا توجد رسائل معلقة" if age is None else f"{int(age)} ثانية"
    lines = [
        f"🩺 حالة {name}",
        f"الوضع: {labels.get(snapshot.get('mode'), labels['unknown'])}",
        f"قاعدة البيانات: {labels.get(snapshot.get('database'), labels['unknown'])}",
        f"Outbox: {labels.get(snapshot.get('outbox'), labels['unknown'])}",
        (
            f"الرسائل: معلقة {int(snapshot.get('pending', 0))} | "
            f"قيد الإرسال {int(snapshot.get('inflight', 0))} | "
            f"تم التسليم {int(snapshot.get('delivered', 0))} | "
            f"ميتة {int(snapshot.get('dead', 0))}"
        ),
        f"عمر أقدم رسالة معلقة: {age_text}",
        f"عامل الاستعادة: {labels.get(snapshot.get('worker'), labels['unknown'])}",
        f"إعدادات المخاطر: {labels.get(snapshot.get('risk_config'), labels['unknown'])}",
        *([f"سبب الحظر: {risk_reason}"] if risk_reason else []),
    ]
    if snapshot.get("signals_only"):
        lines.extend([
            f"Signal decision: {snapshot.get('signal_decision', 'NOT_GENERATED')}",
            "Mode: SIGNALS ONLY",
            "Execution eligibility: NOT_APPLICABLE",
            f"Commission status: {snapshot.get('commission_status', 'INCOMPLETE')}",
            "Signal performance costs: spread included / commission excluded",
        ])
    return "\n".join(lines)
