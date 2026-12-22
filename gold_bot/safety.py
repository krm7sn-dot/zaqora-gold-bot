"""Central fail-closed gate for external side effects.

UNIFIED_DRY_RUN defaults to enabled. Every external provider entry point and
polling startup must consult this gate before doing work.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar


_MARKET_DIAGNOSTICS_READONLY: ContextVar[bool] = ContextVar(
    "gold_market_diagnostics_readonly", default=False
)


@contextmanager
def market_diagnostics_readonly_scope():
    """Temporarily permit Gold market-data reads for the explicit diagnostics CLI.

    This capability is context-local, does not mutate environment/configuration,
    and never authorizes AI, Telegram, polling, messaging, or order operations.
    """
    token = _MARKET_DIAGNOSTICS_READONLY.set(True)
    try:
        yield
    finally:
        _MARKET_DIAGNOSTICS_READONLY.reset(token)


class SafetyGateBlocked(RuntimeError):
    """Raised when a dry-run configuration attempts an external side effect."""


class SafetyGate:
    ENV_NAME = "UNIFIED_DRY_RUN"
    TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
    FALSE_VALUES = frozenset({"0", "false", "no", "off"})
    _default_environment: Mapping[str, str] | None = None

    @classmethod
    def configure_environment(cls, environ: Mapping[str, str] | None) -> None:
        """Set an explicit application config snapshot without changing os.environ."""
        cls._default_environment = environ

    @classmethod
    def dry_run_enabled(cls, environ=None) -> bool:
        if environ is None:
            # Explicit process values remain authoritative; otherwise use the
            # immutable unified .env snapshot loaded by the application.
            env = (
                os.environ
                if cls.ENV_NAME in os.environ or cls._default_environment is None
                else cls._default_environment
            )
        else:
            env = environ
        raw = str(env.get(cls.ENV_NAME, "1")).strip().lower()
        if raw in cls.TRUE_VALUES:
            return True
        if raw in cls.FALSE_VALUES:
            return False
        raise ValueError(
            f"{cls.ENV_NAME} must be one of: 1, 0, true, false, yes, no, on, off."
        )

    @classmethod
    def require_external_access(cls, action: str, environ=None) -> None:
        if cls.dry_run_enabled(environ):
            raise SafetyGateBlocked(
                f"Blocked external action '{action}': {cls.ENV_NAME} is enabled."
            )

    @classmethod
    def require_polling(cls, environ=None) -> None:
        cls.require_external_access("telegram_polling", environ)

    @classmethod
    def require_admin_polling(
        cls, *, admin_commands_only: bool, environ=None
    ) -> None:
        """Permit Telegram polling only for the restricted admin-only dry-run UI."""
        if not admin_commands_only:
            raise SafetyGateBlocked(
                "Blocked admin polling: ADMIN_COMMANDS_ONLY must be enabled."
            )
        if not cls.dry_run_enabled(environ):
            raise SafetyGateBlocked(
                "Blocked admin polling: UNIFIED_DRY_RUN must remain enabled."
            )

    @classmethod
    def require_market_data(cls, environ=None) -> None:
        if cls.dry_run_enabled(environ) and not _MARKET_DIAGNOSTICS_READONLY.get():
            raise SafetyGateBlocked(
                f"Blocked external action 'market_data_api': {cls.ENV_NAME} is enabled."
            )

    @classmethod
    def require_ai_provider(cls, environ=None) -> None:
        cls.require_external_access("ai_provider_api", environ)

    @classmethod
    def require_telegram_send(cls, environ=None) -> None:
        cls.require_external_access("telegram_send", environ)



class ExecutionBlocked(RuntimeError):
    """Raised for every execution attempt; this repository has no execution adapter."""


def require_execution_allowed(action: str, environ=None) -> None:
    """Fail closed for all trade/position execution operations.

    Signals-only mode is always non-executable. Legacy mode also remains
    non-executable: this feature must never introduce trading capability.
    Any future adapter must call this guard at its own entry point.
    """
    from gold_bot.config import gold_signals_only_enabled

    normalized = str(action or "").strip().lower()
    allowed_actions = {
        "create_order", "modify_order", "close_order",
        "open_position", "modify_position", "close_position",
        "execution_adapter",
    }
    if normalized not in allowed_actions:
        raise ExecutionBlocked("Unknown execution action is blocked.")
    if gold_signals_only_enabled(environ):
        raise ExecutionBlocked(
            f"Execution '{normalized}' is disabled by GOLD_SIGNALS_ONLY."
        )
    raise ExecutionBlocked(
        f"Execution '{normalized}' is unavailable: no execution adapter is enabled."
    )
