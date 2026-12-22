"""Persistence-gated signal delivery tests for this standalone engine."""
import asyncio

import pytest

from gold_bot.persistence import SignalPersistenceError, persist_before_delivery
from gold_bot import telegram_outbox


def test_record_failure_blocks_delivery_and_hides_exception_details():
    delivered = []

    def record(*args):
        raise RuntimeError("private database detail")

    async def deliver():
        delivered.append(True)

    with pytest.raises(SignalPersistenceError, match="delivery blocked") as error:
        asyncio.run(persist_before_delivery(record, deliver, "CALL"))

    assert delivered == []
    assert "private database detail" not in str(error.value)


@pytest.mark.parametrize("receipt", [None, False, 0])
def test_unconfirmed_record_blocks_delivery(receipt):
    delivered = []

    async def deliver():
        delivered.append(True)

    with pytest.raises(SignalPersistenceError, match="not confirmed"):
        asyncio.run(persist_before_delivery(lambda: receipt, deliver))

    assert delivered == []


def test_delivery_starts_only_after_true_commit_receipt():
    events = []

    def record(*args):
        events.append(("record", args))
        return True

    async def deliver():
        events.append(("deliver", None))
        return "telegram-message"

    result = asyncio.run(persist_before_delivery(record, deliver, "CALL", "PAIR"))

    assert result == "telegram-message"
    assert events == [
        ("record", ("CALL", "PAIR")),
        ("deliver", None),
    ]


def test_delivery_failure_does_not_rewrite_successful_persistence():
    events = []

    def record():
        events.append("committed")
        return True

    async def deliver():
        events.append("delivery-attempted")
        raise OSError("delivery unavailable")

    with pytest.raises(OSError, match="delivery unavailable"):
        asyncio.run(persist_before_delivery(record, deliver))

    assert events == ["committed", "delivery-attempted"]


def test_telegram_adapter_shares_the_same_persistence_exception():
    assert telegram_outbox.SignalPersistenceError is SignalPersistenceError


def test_directional_handlers_use_the_package_local_outbox_adapter():
    from pathlib import Path
    source_path = Path(__file__).resolve().parents[1] / "gold_bot" / "gold_bot.py"
    source = source_path.read_text(encoding="utf-8")
    assert "from gold_bot.telegram_outbox import" in source
    call_sites = (
        source.count("await persist_signal_and_dispatch(")
        + source.count("await persist_signal_deliveries_and_dispatch(")
    )
    assert call_sites >= 3
