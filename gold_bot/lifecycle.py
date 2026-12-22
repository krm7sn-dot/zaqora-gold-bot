"""Bounded shutdown helpers for engine-owned asyncio tasks."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable


async def cancel_and_wait(
    tasks: Iterable[asyncio.Task],
    *,
    engine: str,
    timeout: float = 15.0,
    cancel: Iterable[asyncio.Task] | None = None,
    cancellation_timeout: float = 1.0,
) -> None:
    """Wait for tasks, then drain cancellation of explicitly selected tasks.

    The initial wait is bounded by `timeout`. Tasks listed in `cancel` (all
    selected tasks by default) receive cancellation and get a second, bounded
    opportunity to run their cleanup handlers. Other pending tasks are reported
    but deliberately left running.
    """
    if timeout < 0 or cancellation_timeout < 0:
        raise ValueError("Shutdown timeouts must be non-negative.")

    selected = tuple(task for task in tasks if task is not None)
    if not selected:
        return

    to_cancel = tuple(task for task in (cancel if cancel is not None else selected) if task is not None)
    cancel_set = set(to_cancel)
    for task in to_cancel:
        if not task.done():
            task.cancel()

    done, pending = await asyncio.wait(selected, timeout=timeout)
    timed_out = set(pending)
    cancellation_pending = tuple(task for task in pending if task in cancel_set)
    cancellation_done: set[asyncio.Task] = set()
    still_cancelling: set[asyncio.Task] = set()
    if cancellation_pending:
        cancellation_done, still_cancelling = await asyncio.wait(
            cancellation_pending,
            timeout=cancellation_timeout,
        )

    for task in done | cancellation_done:
        if task.cancelled():
            logging.debug("%s background task cancelled during shutdown: %s", engine, task.get_name())
            continue
        try:
            error = task.exception()
        except asyncio.CancelledError:
            logging.debug("%s background task cancelled during shutdown: %s", engine, task.get_name())
            continue
        if error is not None:
            logging.error(
                "%s background task failed during shutdown (%s)",
                engine, type(error).__name__,
            )

    for task in timed_out:
        if task in still_cancelling:
            logging.error(
                "%s background task did not finish cancellation within %.1f seconds: %s",
                engine, cancellation_timeout, task.get_name(),
            )
        elif task not in cancel_set:
            logging.error(
                "%s background task did not stop within %.1f seconds (left running): %s",
                engine, timeout, task.get_name(),
            )
