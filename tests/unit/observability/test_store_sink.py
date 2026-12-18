"""Observability's object-store sink is installed by the bootstrap, not imported (FND-4260).

``application_sdk.observability`` does not import storage (storage logs through
observability, so that import was a cycle). The process bootstrap installs the
sink instead. These tests pin both halves: every bootstrap installs it, and an
export with no sink installed is dropped with one WARNING instead of silently.

They also pin the default batch sizes (FND-5660): at normal volume the flush
interval, not the record count, decides when an object is uploaded.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest import mock

import msgspec
import pytest

from application_sdk import constants
from application_sdk.observability import observability
from application_sdk.storage._observability_sink import (
    install_observability_store_sink,
)


@pytest.fixture
def no_sink(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability, "_store_sink", None)
    monkeypatch.setattr(observability, "_missing_sink_warned", False)


def _never_called() -> object:
    raise AssertionError("no store is built without a sink")


@pytest.mark.usefixtures("no_sink")
class TestNoSinkInstalled:
    async def test_export_is_dropped_with_one_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.WARNING)
        for n in range(3):
            local = tmp_path / f"batch-{n}.json.gz"
            local.write_bytes(b"x")
            await observability._upload_to_observability_stores(
                str(local),
                f"artifacts/apps/observability/logs/{n}.json.gz",
                get_deployment_store=_never_called,
                get_upstream_store=_never_called,
            )
            # The local file is deleted either way: no disk leak per flush.
            assert not local.exists()
        warnings = [
            r for r in caplog.records if "No object-store sink installed" in r.message
        ]
        assert len(warnings) == 1
        assert warnings[0].levelno == logging.WARNING

    def test_store_getter_raises_not_configured(self) -> None:
        from application_sdk._context_errors import ObjectStoreNotConfiguredError

        observability.AtlanObservability._deployment_store = None
        with pytest.raises(ObjectStoreNotConfiguredError):
            observability.AtlanObservability._get_deployment_store()

    def test_no_binding_error_is_transient(self) -> None:
        from application_sdk.storage.errors import StorageBindingNotFoundError

        assert not observability._is_transient_binding_error(
            StorageBindingNotFoundError("deployment-objectstore")
        )


class TestSinkInstalled:
    async def test_export_uploads_through_storage_without_a_sidecar(
        self, tmp_path: Path
    ) -> None:
        local = tmp_path / "batch.json.gz"
        local.write_bytes(b"x")
        store = object()
        with mock.patch(
            "application_sdk.storage.upload_file", new=mock.AsyncMock()
        ) as upload:
            await observability._upload_to_observability_stores(
                str(local),
                "artifacts/apps/observability/logs/k.json.gz",
                get_deployment_store=lambda: store,  # type: ignore[arg-type, return-value]
                get_upstream_store=_never_called,  # type: ignore[arg-type]
            )
        upload.assert_awaited_once_with(
            "artifacts/apps/observability/logs/k.json.gz",
            local_path=str(local),
            store=store,
            write_sidecar=False,
        )

    def test_binding_boot_race_is_transient(self) -> None:
        from application_sdk.storage.errors import (
            StorageBindingBrokenError,
            StorageBindingNotFoundError,
            StorageConfigError,
        )

        assert observability._is_transient_binding_error(
            StorageBindingNotFoundError("deployment-objectstore")
        )
        assert observability._is_transient_binding_error(
            StorageBindingBrokenError("deployment-objectstore")
        )
        assert not observability._is_transient_binding_error(
            StorageConfigError("unsupported binding type")
        )


@pytest.mark.usefixtures("no_sink")
class TestBootstrapsInstallTheSink:
    def test_create_app_handler_service(self) -> None:
        from application_sdk.handler.service import create_app_handler_service
        from tests.unit.handler._service_support import _TestHandler

        create_app_handler_service(_TestHandler(), app_name="sink-test")
        assert observability._store_sink is not None

    def test_create_worker(self) -> None:
        from application_sdk.execution._temporal import worker

        with mock.patch.object(
            worker,
            "install_observability_store_sink",
            wraps=install_observability_store_sink,
        ) as install:
            # The sink goes in first, before the worker reads its client.
            with pytest.raises(AttributeError, match="'config'"):
                worker.create_worker(None)  # type: ignore[arg-type]
        install.assert_called_once_with()
        assert observability._store_sink is not None

    def test_importing_main(self) -> None:
        # A fresh interpreter: this process imported main long ago.
        code = (
            "import application_sdk.main\n"
            "from application_sdk.observability import observability as o\n"
            "assert o._store_sink is not None, 'main installed no sink'\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
        )
        assert result.returncode == 0, result.stderr[-2000:]


class _CountingSink(observability.AtlanObservability[dict[str, Any]]):
    """Store sink forced on, with uploads counted instead of sent."""

    def process_record(self, record: dict[str, Any]) -> dict[str, Any]:
        return record

    def export_record(self, record: dict[str, Any]) -> None:
        pass

    def _store_sink_enabled(self) -> bool:
        return True


@pytest.fixture
def _fresh_instances():
    observability.AtlanObservability._reset_for_testing()
    yield
    observability.AtlanObservability._reset_for_testing()


_BATCH_ENV_VARS = (
    "ATLAN_LOG_BATCH_SIZE",
    "ATLAN_LOG_FLUSH_INTERVAL_SECONDS",
    "ATLAN_METRICS_BATCH_SIZE",
    "ATLAN_METRICS_FLUSH_INTERVAL_SECONDS",
)


@pytest.fixture(scope="module")
def shipped_defaults() -> dict[str, tuple[int, int]]:
    """The batch size and interval each signal ships with, read with no override.

    ``constants`` reads the environment at import, so the values this process
    holds may be an operator's or CI's, not the defaults. A fresh interpreter
    with the four variables removed reads the shipped ones.
    """
    env = {k: v for k, v in os.environ.items() if k not in _BATCH_ENV_VARS}
    code = (
        "import msgspec\n"
        "from application_sdk import constants as c\n"
        "print(msgspec.json.encode({\n"
        "    'logs': [c.LOG_BATCH_SIZE, c.LOG_FLUSH_INTERVAL_SECONDS],\n"
        "    'metrics': [c.METRICS_BATCH_SIZE, c.METRICS_FLUSH_INTERVAL_SECONDS],\n"
        "}).decode())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=True,
    )
    loaded = msgspec.json.decode(result.stdout.strip().splitlines()[-1])
    return {signal: (size, interval) for signal, (size, interval) in loaded.items()}


@pytest.mark.usefixtures("_fresh_instances")
class TestDefaultBatchSizeLetsTheIntervalDecide:
    """10,000 lines inside one flush interval make a handful of objects, not 100.

    Each flush writes and uploads one gzip object per hour partition its
    records span, so one here: every record carries the same timestamp. At the
    old default batch size of 100, this burst made about 100 uploads of ~1 KiB
    each.
    """

    @pytest.mark.parametrize("signal", ["logs", "metrics"])
    async def test_ten_thousand_records_make_at_most_ten_uploads(
        self,
        tmp_path: Path,
        signal: str,
        shipped_defaults: dict[str, tuple[int, int]],
    ) -> None:
        batch_size, flush_interval = shipped_defaults[signal]
        sink = _CountingSink(
            batch_size=batch_size,
            flush_interval=flush_interval,
            data_dir=str(tmp_path / "observability"),
            file_name=constants.LOG_FILE_NAME,
        )
        uploads: list[str] = []

        async def _record_upload(local_path: str, remote_key: str) -> None:
            uploads.append(remote_key)
            Path(local_path).unlink()

        now = time.time()
        # The burst happens inside one interval: the sink's clock stands still
        # at its last flush, so only the size trigger can start a flush and
        # the count measures it alone, however slow the runner.
        frozen_clock = mock.Mock(return_value=sink._last_flush_time)
        with (
            mock.patch.object(sink, "_upload_and_delete", new=_record_upload),
            mock.patch.object(observability, "monotonic", new=frozen_clock),
        ):
            for n in range(10_000):
                sink.add_record({"timestamp": now, "message": f"line {n}"})
                if n % 500 == 0:
                    # Let started flushes run, as a real activity's awaits do.
                    await asyncio.sleep(0)
            await asyncio.gather(*list(sink._flush_tasks))
            remaining, sink._buffer = sink._buffer, []
            await sink._flush_records(remaining)

        assert 1 <= len(uploads) <= 10, len(uploads)
