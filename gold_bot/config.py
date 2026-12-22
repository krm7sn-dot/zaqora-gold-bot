"""Gold-only environment configuration."""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import MappingProxyType
from typing import Iterator, Mapping

from config_utils import add_env_file_defaults

GOLD_DIR = Path(__file__).resolve().parent
GOLD_ENV_FILE = GOLD_DIR / ".env"
_FOREIGN_ENGINE_PREFIXES = ("QAWI_", "FOREX_", "FX_", "MARSHAL_")
_ACTIVE_GOLD_ENV: ContextVar[Mapping[str, str] | None] = ContextVar(
    "gold_bot_active_environment", default=None
)


@contextmanager
def engine_environment_scope(environ: Mapping[str, str]) -> Iterator[Mapping[str, str]]:
    """Temporarily bind an explicit immutable Gold config snapshot."""
    snapshot = MappingProxyType(_gold_owned_values(environ))
    token = _ACTIVE_GOLD_ENV.set(snapshot)
    try:
        yield snapshot
    finally:
        _ACTIVE_GOLD_ENV.reset(token)


def load_gold_environment(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> Mapping[str, str]:
    values = _gold_owned_values(os.environ if environ is None else environ)
    path = GOLD_ENV_FILE if env_file is None else Path(env_file)
    add_env_file_defaults(path, values)
    return MappingProxyType(_gold_owned_values(values))


def current_engine_environment(name: str | None = None) -> Mapping[str, str]:
    if name not in (None, "gold"):
        raise ValueError("Gold configuration cannot load another engine.")
    scoped = _ACTIVE_GOLD_ENV.get()
    return scoped if scoped is not None else load_gold_environment()


def _is_forex_setting(key: str) -> bool:
    return str(key).upper().startswith(_FOREIGN_ENGINE_PREFIXES)


def _gold_owned_values(environ: Mapping[str, str]) -> dict[str, str]:
    """Copy an environment while excluding keys owned by Forex/Qawi."""
    return {key: value for key, value in environ.items() if not _is_forex_setting(key)}


def engine_env_get(
    key: str,
    default: str = "",
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve explicit mapping, active Gold snapshot, then standalone Gold env."""
    if _is_forex_setting(key):
        raise ValueError("Gold configuration cannot access Forex-scoped settings.")
    env = environ if environ is not None else current_engine_environment("gold")
    return str(env.get(key, default))


def gold_signals_only_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return explicit Gold signals-only mode; default remains legacy mode."""
    value = engine_env_get("GOLD_SIGNALS_ONLY", "0", environ)
    return parse_bool(value, name="GOLD_SIGNALS_ONLY", default=False)


def parse_bool(
    value: str | None,
    *,
    name: str,
    default: bool = True,
) -> bool:
    normalized = (
        str(value).strip().lower()
        if value is not None
        else ("1" if default else "0")
    )
    if not normalized:
        raise ValueError(f"{name} must not be empty.")
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"{name} must be one of: 1, 0, true, false, yes, no, on, off."
    )
