"""Guards on the repo's integration ``run_worker`` and ``temporal_client`` fixtures.

Each fixture is driven through ``__wrapped__`` with its factory
(``create_worker`` / ``create_temporal_client``) stubbed, so no Temporal
server is needed: the tests check only which arguments reach the factory.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from application_sdk.execution._temporal import backend as backend_module
from application_sdk.execution._temporal import worker as worker_module
from tests.integration import conftest as integration_conftest


class _CreateWorkerStub:
    """Record each ``create_worker`` call and return a no-op async context."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def __call__(self, *args: object, **kwargs: object) -> object:
        self.calls.append((args, kwargs))

        @asynccontextmanager
        async def _noop() -> AsyncIterator[None]:
            yield

        return _noop()


@pytest.fixture
def create_worker_stub(monkeypatch: pytest.MonkeyPatch) -> _CreateWorkerStub:
    stub = _CreateWorkerStub()
    monkeypatch.setattr(worker_module, "create_worker", stub)
    return stub


def _run_worker_factory():
    client = object()
    factory = integration_conftest.run_worker.__wrapped__(client, "integ-queue")
    return client, factory


async def test_run_worker_sets_fail_run_on_nondeterminism(
    create_worker_stub: _CreateWorkerStub,
) -> None:
    client, factory = _run_worker_factory()

    async with factory():
        pass

    assert len(create_worker_stub.calls) == 1
    args, kwargs = create_worker_stub.calls[0]
    assert args == (client, "integ-queue")
    assert kwargs["fail_run_on_nondeterminism"] is True
    assert kwargs["shutdown_drain_delay_seconds"] == 0


async def test_run_worker_caller_can_override_fail_run_on_nondeterminism(
    create_worker_stub: _CreateWorkerStub,
) -> None:
    _, factory = _run_worker_factory()

    async with factory(fail_run_on_nondeterminism=False):
        pass

    _, kwargs = create_worker_stub.calls[0]
    assert kwargs["fail_run_on_nondeterminism"] is False


async def test_temporal_client_disables_prometheus_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client must not bind the fixed-port Prometheus exporter.

    With it on, a second integration session on the same host fails every
    test at fixture setup with "Address already in use".
    """
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    sentinel = object()

    async def _stub(*args: object, **kwargs: object) -> object:
        calls.append((args, kwargs))
        return sentinel

    monkeypatch.setattr(backend_module, "create_temporal_client", _stub)

    client = await integration_conftest.temporal_client.__wrapped__("integ-host:7233")

    assert client is sentinel
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == ("integ-host:7233",)
    assert kwargs["enable_prometheus"] is False
