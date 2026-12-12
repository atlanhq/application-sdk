"""A cancel during the validation spill dir's creation leaves no dir (FND-5717).

``run_in_thread`` cannot stop a running thread, so a cancel that lands while
``mkdtemp`` runs used to drop the path it went on to create.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from unittest.mock import patch

from application_sdk.storage import _app_tasks


def _never_called() -> None:
    raise AssertionError("the scan must not start after a cancel")


async def _until(event: threading.Event) -> None:
    while not event.is_set():
        await asyncio.sleep(0.01)


async def test_cancel_while_creating_the_spill_dir_removes_it(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    made: list[str] = []
    real_make = _app_tasks._make_validation_spill_dir

    def _slow_make(root: str) -> str:
        # A slow scratch volume: the dir is created only after the caller has
        # been cancelled.
        started.set()
        assert release.wait(30), "test never released the creating thread"
        path = real_make(root)
        made.append(path)
        return path

    with (
        patch.object(_app_tasks, "_make_validation_spill_dir", _slow_make),
        patch("application_sdk.constants.TEMPORARY_PATH", str(tmp_path)),
    ):
        task = asyncio.create_task(_app_tasks._run_validation_isolated(_never_called))
        await asyncio.wait_for(_until(started), timeout=30)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("the cancel did not propagate")

        release.set()
        # The bound only decides how long a leak takes to fail.
        await asyncio.wait_for(_until_removed(made), timeout=15)
    assert not list(tmp_path.glob("atlan_validation_spill_*"))


async def _until_removed(made: list[str]) -> None:
    """Wait until the creating thread has made its dir and it is gone again."""
    while not made or Path(made[0]).exists():
        await asyncio.sleep(0.02)
