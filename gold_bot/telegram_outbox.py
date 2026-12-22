"""Explicit Telegram adapter for the durable delivery outbox.

This module never starts polling, workers, or network activity at import time.
Call persist_signal_and_dispatch() from an already-running application handler.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from telegram import InlineKeyboardMarkup, ReplyKeyboardMarkup

from gold_bot.outbox import dispatch_pending
from gold_bot.safety import SafetyGate
from gold_bot.persistence import SignalPersistenceError


def _markup_payload(markup: Any) -> dict[str, Any] | None:
    if markup is None:
        return None
    if not hasattr(markup, "to_dict"):
        raise TypeError("reply_markup must be a Telegram markup object")
    value = markup.to_dict()
    if not isinstance(value, dict):
        raise TypeError("reply_markup serialization failed")
    return value


def telegram_message(
    chat_id: int,
    *,
    text: str | None = None,
    sticker: str | None = None,
    photo: str | None = None,
    reply_markup: Any = None,
) -> dict[str, Any]:
    """Build a minimal JSON-safe message description for an outbox item."""
    if sum(value is not None for value in (text, sticker, photo)) != 1:
        raise ValueError("exactly one Telegram message content is required")
    message: dict[str, Any] = {"chat_id": int(chat_id)}
    if text is not None:
        message.update(kind="text", text=str(text))
    elif sticker is not None:
        message.update(kind="sticker", file_id=str(sticker))
    else:
        message.update(kind="photo", file_id=str(photo))
    markup = _markup_payload(reply_markup)
    if markup is not None:
        message["reply_markup"] = markup
    return message


async def _send_message(bot: Any, message: dict[str, Any]) -> None:
    SafetyGate.require_telegram_send()
    kind = message.get("kind")
    chat_id = int(message["chat_id"])
    markup_data = message.get("reply_markup")
    markup = None
    if markup_data:
        if "inline_keyboard" in markup_data:
            markup = InlineKeyboardMarkup.de_json(markup_data, bot)
        elif "keyboard" in markup_data:
            markup = ReplyKeyboardMarkup.de_json(markup_data, bot)
        else:
            raise ValueError("unsupported Telegram reply markup")

    if kind == "text":
        await bot.send_message(
            chat_id=chat_id, text=str(message["text"]), reply_markup=markup
        )
    elif kind == "sticker":
        # Let delivery failures reach dispatch_pending so the lease is released
        # for retry instead of incorrectly acknowledging an unsent message.
        await bot.send_sticker(chat_id=chat_id, sticker=str(message["file_id"]))
    elif kind == "photo":
        await bot.send_photo(chat_id=chat_id, photo=str(message["file_id"]))
    else:
        raise ValueError("unsupported Telegram outbox message kind")


async def dispatch_telegram_outbox(
    db_path: str,
    bot: Any,
    *,
    limit: int = 20,
) -> dict[str, int]:
    """Dispatch one bounded batch through the existing application's Bot."""
    async def sender(payload: dict[str, Any]) -> None:
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("outbox payload has no messages")
        if any(not isinstance(message, dict) for message in messages):
            raise ValueError("invalid outbox message")
        has_text_fallback = any(message.get("kind") == "text" for message in messages)
        for message in messages:
            try:
                await _send_message(bot, message)
            except Exception as exc:
                # Stickers/photos are optional decoration when the same durable
                # delivery includes its text signal. A media-only item must
                # still fail so dispatch_pending can retry it.
                if message.get("kind") in {"sticker", "photo"} and has_text_fallback:
                    logging.warning(
                        "Optional Telegram media delivery failed (%s)",
                        type(exc).__name__,
                    )
                    continue
                raise

    return await dispatch_pending(db_path, sender, limit=limit)


async def persist_signal_deliveries_and_dispatch(
    recorder: Callable[..., bool],
    db_path: str,
    bot: Any,
    *,
    deliveries: list[tuple[str, list[dict[str, Any]]]],
    record_args: tuple[Any, ...],
) -> dict[str, int]:
    """Atomically record a signal and all recipient deliveries before sending."""
    outbox_items = [
        (key, {"messages": messages}) for key, messages in deliveries
    ]
    try:
        if outbox_items:
            persisted = await asyncio.to_thread(
                recorder, *record_args, outbox_items=outbox_items
            )
        else:
            persisted = await asyncio.to_thread(recorder, *record_args)
    except Exception:
        raise SignalPersistenceError(
            "Signal persistence failed; delivery remains blocked"
        ) from None
    if persisted is not True:
        raise SignalPersistenceError(
            "Signal persistence was not confirmed; delivery remains blocked"
        )
    if not outbox_items:
        return {"claimed": 0, "delivered": 0, "retried": 0}
    return await dispatch_telegram_outbox(db_path, bot)


async def persist_signal_and_dispatch(
    recorder: Callable[..., bool],
    db_path: str,
    bot: Any,
    *,
    delivery_key: str,
    messages: list[dict[str, Any]],
    record_args: tuple[Any, ...],
) -> dict[str, int]:
    """Convenience wrapper for one recipient."""
    return await persist_signal_deliveries_and_dispatch(
        recorder, db_path, bot,
        deliveries=[(delivery_key, messages)],
        record_args=record_args,
    )


async def run_outbox_worker(
    db_path: str,
    bot: Any,
    *,
    interval_seconds: float = 10.0,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Drain due deliveries and recover expired leases for the app lifetime.

    The owning bot application starts this only after its live-mode safety gate
    has passed, and cancels the task during shutdown. No worker starts at import.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    while stop_event is None or not stop_event.is_set():
        try:
            await dispatch_telegram_outbox(db_path, bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.error("Telegram outbox worker iteration failed (%s)", type(exc).__name__)
        if stop_event is None:
            await asyncio.sleep(interval_seconds)
        else:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                pass
