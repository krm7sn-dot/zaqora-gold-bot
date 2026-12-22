import asyncio

import pytest

from unified_bot.lifecycle import cancel_and_wait


def test_cancel_and_wait_drains_task_cancellation_cleanup():
    async def scenario():
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()

        task = asyncio.create_task(worker(), name="cleanup-worker")
        await started.wait()
        await cancel_and_wait(
            [task],
            engine="test",
            timeout=0.01,
            cancellation_timeout=0.1,
        )

        assert cleaned_up.is_set()
        assert task.done()
        assert task.cancelled()

    asyncio.run(scenario())


def test_cancel_and_wait_does_not_cancel_unselected_pending_tasks(caplog):
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def worker():
            started.set()
            await release.wait()

        selected = asyncio.create_task(worker(), name="selected-worker")
        unselected = asyncio.create_task(worker(), name="unselected-worker")
        await started.wait()
        await cancel_and_wait(
            [selected, unselected],
            engine="test",
            timeout=0.01,
            cancellation_timeout=0.1,
            cancel=[selected],
        )

        assert selected.cancelled()
        assert not unselected.done()
        assert "left running" in caplog.text

        unselected.cancel()
        with pytest.raises(asyncio.CancelledError):
            await unselected

    asyncio.run(scenario())


def test_cancel_and_wait_reports_tasks_that_suppress_cancellation(caplog):
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def stubborn_worker():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()

        task = asyncio.create_task(stubborn_worker(), name="stubborn-worker")
        await started.wait()
        await cancel_and_wait(
            [task],
            engine="test",
            timeout=0.01,
            cancellation_timeout=0.01,
        )

        assert not task.done()
        assert "did not finish cancellation" in caplog.text

        release.set()
        await task

    asyncio.run(scenario())


def test_cancel_and_wait_rejects_negative_timeouts():
    async def scenario():
        with pytest.raises(ValueError, match="non-negative"):
            await cancel_and_wait([], engine="test", timeout=-1)

    asyncio.run(scenario())
