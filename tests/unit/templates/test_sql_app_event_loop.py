"""FND-282: the SqlApp extract/transform bodies must not starve the event loop.

``SqlApp`` is the base class every SQL connector inherits, so a blocking loop
in ``extract_entity`` / ``transform_entity`` is a fleet-wide starvation site:
the auto-heartbeat coroutine cannot run, and Temporal kills an activity that
was making progress throughout (ADR-0010, ADR-0018 *Problem 2*).

``transform_entity`` is the sharper case — it maps every raw record for the
entity (JSON parse, the connector's ``map_*`` function, serialise, write) with
no await anywhere in the loop, so its hold scales with the source table.

Both tests drive the real method with the blocking cost routed through a
:class:`~tests.unit.loop_probe.LoopProbe`, which proves the loop ran while the
cost was being paid. That asserts the property that matters rather than which
callable was handed to ``run_in_thread``. An earlier version counted ticker
ticks against a control offload; that measured how much CPU the loop thread got
on the runner and still failed one matrix cell at random (FND-360, FND-4018).
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, ClassVar

import msgspec
import pytest

from application_sdk.clients.sql import BaseSQLClient
from application_sdk.templates import _sql_app_entity as sql_app_entity
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionTaskInput,
    TransformInput,
)
from application_sdk.templates.sql_app import SqlApp
from tests.unit.loop_probe import LoopProbe


class _FakeSqlClient(BaseSQLClient):
    """In-process SQL client yielding one fixed batch — no network, no driver."""

    _ROWS: ClassVar[list[dict[str, Any]]] = [
        {"database_name": "prod"},
        {"database_name": "stage"},
    ]

    def __init__(self) -> None:
        pass  # skip BaseSQLClient.__init__ — no DB_CONFIG needed for the fake

    async def load(self, credentials: dict[str, Any] | None = None) -> None:
        return None

    async def close(self) -> None:
        return None

    async def run_query(self, query: str, batch_size: int = 100_000):
        yield self._ROWS


class _SlowMapperApp(SqlApp):
    """SqlApp whose mapper is expensive, standing in for a real pyatlan mapper."""

    sql_client_class: ClassVar[type[BaseSQLClient] | None] = _FakeSqlClient
    _app_registered: ClassVar[bool] = True

    fetch_database_sql: ClassVar[str] = "SELECT 1"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.mapped = 0
        self.probe = LoopProbe()

    def map_database(
        self, record: dict[str, Any], connection_qn: str
    ) -> dict[str, Any]:
        # Charge the cost once — a real mapper's per-record cost times a large
        # table is what produces the multi-second holds seen in production.
        if self.mapped == 0:
            self.probe.block()
        self.mapped += 1
        return {
            "typeName": "Database",
            "attributes": {
                "name": record["database_name"],
                "qualifiedName": f"{connection_qn}/{record['database_name']}",
            },
        }


def _extract_input(tmp_path: Path) -> ExtractionTaskInput:
    return ExtractionTaskInput(
        workflow_id="wf-test",
        output_path=str(tmp_path),
        output_prefix=str(tmp_path),
        exclude_filter="",
        include_filter="",
        temp_table_regex="",
    )


def _transform_input(tmp_path: Path) -> TransformInput:
    return TransformInput(
        workflow_id="wf-test",
        output_path=str(tmp_path),
        output_prefix=str(tmp_path),
        exclude_filter="",
        include_filter="",
        temp_table_regex="",
        raw_file=None,
    )


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> _SlowMapperApp:
    instance = _SlowMapperApp()

    async def _fake_init(self: Any, _input: Any) -> BaseSQLClient:
        return _FakeSqlClient()

    monkeypatch.setattr(SqlApp, "_init_sql_client", _fake_init)
    return instance


async def test_transform_entity_does_not_block_the_loop(
    app: _SlowMapperApp, tmp_path: Path
) -> None:
    raw_dir = tmp_path / "raw" / "database"
    raw_dir.mkdir(parents=True)
    with (raw_dir / "records.json").open("wb") as f:
        for name in ("prod", "stage"):
            f.write(msgspec.json.encode({"database_name": name}))
            f.write(b"\n")

    result = await app.probe.run(
        lambda: app.transform_entity(
            entity_type="database",
            mapper_fn=app.map_database,
            input=_transform_input(tmp_path),
        )
    )

    assert result.total_record_count == 2
    assert app.mapped == 2, "the mapper never ran"
    app.probe.assert_loop_stayed_free("transform_entity")


async def test_extract_entity_does_not_block_the_loop(
    app: _SlowMapperApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from application_sdk.common.asset_serialization import (
        raw_record_bytes as real_dumps,
    )

    slowed = {"done": False}

    def _slow_dumps(*args: Any, **kwargs: Any) -> bytes:
        # Charge the cost once, standing in for a full 10k-row batch.
        if not slowed["done"]:
            slowed["done"] = True
            app.probe.block()
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(
        "application_sdk.templates._sql_app_entity.raw_record_bytes", _slow_dumps
    )

    result = await app.probe.run(
        lambda: app.extract_entity(
            entity_type="database",
            sql_template=_SlowMapperApp.fetch_database_sql,
            input=_extract_input(tmp_path),
        )
    )

    assert result.total_record_count == 2
    assert slowed["done"], "the serialise path never ran"
    app.probe.assert_loop_stayed_free("extract_entity")


async def test_extract_entity_writes_each_batch_off_the_loop(
    app: _SlowMapperApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The batch *write* is offloaded too, not only its serialisation.

    A batch has no byte bound, so its write to a slow or contended volume can
    hold the loop past the heartbeat on its own.
    """
    real_open = open
    write_threads: list[int] = []

    class _ProbedFile:
        def __init__(self, fh: Any) -> None:
            self._fh = fh

        def write(self, data: bytes) -> int:
            write_threads.append(threading.get_ident())
            app.probe.block()
            return self._fh.write(data)

        def __enter__(self) -> _ProbedFile:
            return self

        def __exit__(self, *exc: object) -> None:
            self._fh.close()

    monkeypatch.setattr(
        sql_app_entity,
        "open",
        lambda *a, **k: _ProbedFile(real_open(*a, **k)),
        raising=False,
    )

    result = await app.probe.run(
        lambda: app.extract_entity(
            entity_type="database",
            sql_template=_SlowMapperApp.fetch_database_sql,
            input=_extract_input(tmp_path),
        )
    )

    assert result.total_record_count == 2
    assert write_threads, "the batch was never written"
    assert threading.get_ident() not in write_threads, "a batch write ran on the loop"
    app.probe.assert_loop_stayed_free("extract_entity batch write")


async def test_cancelled_extract_closes_the_file_only_after_the_write_returns(
    app: _SlowMapperApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancellation never closes the output handle under a live writer.

    The handle crosses into the blocking pool for the write, and that thread
    cannot be killed (ADR-0010). Cancel the activity while a write is blocked:
    the write must return before the file is closed, or the thread would write
    on into a closed (or retry-reopened) file.
    """
    real_open = open
    events: list[str] = []
    writing = threading.Event()
    release = threading.Event()

    class _GatedFile:
        def __init__(self, fh: Any) -> None:
            self._fh = fh

        def write(self, data: bytes) -> int:
            events.append("write-start")
            writing.set()
            release.wait(10)
            n = self._fh.write(data)
            events.append("write-end")
            return n

        def __enter__(self) -> _GatedFile:
            return self

        def __exit__(self, *exc: object) -> None:
            events.append("close")
            self._fh.close()

    monkeypatch.setattr(
        sql_app_entity,
        "open",
        lambda *a, **k: _GatedFile(real_open(*a, **k)),
        raising=False,
    )

    task = asyncio.ensure_future(
        app.extract_entity(
            entity_type="database",
            sql_template=_SlowMapperApp.fetch_database_sql,
            input=_extract_input(tmp_path),
        )
    )
    assert await asyncio.to_thread(writing.wait, 10), "the write never started"
    task.cancel()
    # Give the cancellation a turn to reach the extract before the write ends.
    await asyncio.sleep(0.05)
    assert "close" not in events, "the file closed while the write was blocked"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert events == ["write-start", "write-end", "close"]
