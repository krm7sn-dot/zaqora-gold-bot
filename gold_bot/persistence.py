"""Standalone-safe primitives for deterministic SQLite and gated delivery.

The recorder must return True only after its transaction commits. This helper
blocks delivery when persistence fails or cannot be confirmed.
"""
from __future__ import annotations

import asyncio
from typing import Callable


class SignalPersistenceError(RuntimeError):
    """Safe-to-display error that never includes provider exception details."""


async def persist_before_delivery(
    recorder: Callable[..., bool],
    delivery: Callable[[], object],
    *record_args: object,
) -> object:
    try:
        persisted = await asyncio.to_thread(recorder, *record_args)
    except Exception:
        raise SignalPersistenceError("Signal persistence failed; delivery blocked") from None
    if persisted is not True:
        raise SignalPersistenceError("Signal persistence not confirmed; delivery blocked")
    return await delivery()
