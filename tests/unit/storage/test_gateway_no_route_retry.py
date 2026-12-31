"""Every store request retries a gateway "no Route matched" 404, and only that 404.

Atlan's ``/api/blobstorage`` route is served through a Kong gateway. A gateway
instance that joins the load balancer before its route table has synced
answers every request with ``404 {"message":"no Route matched with those
values"}`` for a few seconds. The Rust object_store client never retries a 404,
so without a Python-level retry that single blip fails the request. The retry
sits at the store seam (``storage._ops_seam._past_gateway_no_route``), so the
upload, its post-upload HEAD, the integrity sidecar PUT, downloads and listings
share it.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk.errors import STORAGE_GATEWAY_NO_ROUTE
from application_sdk.storage import _ops_listing, _ops_seam, ops
from application_sdk.storage.errors import StorageError, StorageGatewayNoRouteError
from application_sdk.storage.ops import upload_file

# The shape object_store renders a backend HTTP failure in, with the gateway's
# own JSON body. Host and key are synthetic.
_GATEWAY_NO_ROUTE = (
    "Generic S3 error: Error performing PUT "
    "https://gateway.example.invalid/api/blobstorage/artifacts/k in 8ms - "
    "Server returned non-2xx status code: 404 Not Found: "
    '{"message":"no Route matched with those values"}'
)
_PLAIN_NOT_FOUND = (
    "Generic S3 error: Error performing PUT "
    "https://bucket.example.invalid/artifacts/k in 8ms - "
    "Server returned non-2xx status code: 404 Not Found: "
    "<Error><Code>NoSuchBucket</Code><Message>missing</Message></Error>"
)


class _FailingWriterCM:
    """A writer whose close (the multipart completion) raises *message*."""

    def __init__(self, message: str | None) -> None:
        self._message = message

    async def __aenter__(self) -> MagicMock:
        writer = MagicMock()
        writer.write = AsyncMock()
        return writer

    async def __aexit__(self, *exc: object) -> None:
        if self._message is not None:
            raise RuntimeError(self._message)


def _writer_factory(messages: list[str | None]) -> MagicMock:
    """``open_writer_async`` stand-in: the n-th call closes with ``messages[n]``."""
    seq = iter(messages)
    return MagicMock(side_effect=lambda *a, **kw: _FailingWriterCM(next(seq)))


@pytest.fixture
def src(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"payload")
    return path


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """Record the backoff delays instead of sleeping through them.

    Jitter is pinned to 1.0 so the recorded delays are the base delays.
    """
    recorded: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded.append(delay)

    monkeypatch.setattr("application_sdk.storage._ops_seam._retry_sleep", fake_sleep)
    _pin_spread(monkeypatch, 1.0)
    return recorded


def _pin_spread(monkeypatch, factor: float) -> None:
    """Pin the Jitter.SPREAD multiplier the seam's Backoff draws."""
    monkeypatch.setattr(
        "application_sdk.common.backoff.random.uniform", lambda _lo, _hi: factor
    )


@pytest.fixture
def storage_events():
    """Spy on ``_log_storage_event`` while still running it."""
    with patch(
        "application_sdk.storage._ops_stream._log_storage_event",
        wraps=_ops_seam._log_storage_event,
    ) as spy:
        yield spy


def _failure_events(spy) -> list:
    return [c for c in spy.call_args_list if c.kwargs.get("outcome") == "failure"]


async def test_upload_succeeds_after_transient_gateway_no_route(
    src, sleeps, storage_events
) -> None:
    opener = _writer_factory([_GATEWAY_NO_ROUTE, _GATEWAY_NO_ROUTE, None])
    with patch("application_sdk.storage.ops.obstore.open_writer_async", opener):
        digest = await upload_file("k", src, MagicMock(), normalize=False, verify=False)

    assert opener.call_count == 3
    assert isinstance(digest, str)
    assert sleeps == [5.0, 10.0]
    assert _failure_events(storage_events) == []


async def test_other_404_raises_without_retry(src, sleeps) -> None:
    opener = _writer_factory([_PLAIN_NOT_FOUND, None])
    with (
        patch("application_sdk.storage.ops.obstore.open_writer_async", opener),
        pytest.raises(StorageError),
    ):
        await upload_file("k", src, MagicMock(), normalize=False, verify=False)

    assert opener.call_count == 1
    assert sleeps == []


async def test_persistent_gateway_no_route_raises_after_retry_budget(
    src, sleeps, storage_events
) -> None:
    opener = _writer_factory([_GATEWAY_NO_ROUTE] * 5)
    with (
        patch("application_sdk.storage.ops.obstore.open_writer_async", opener),
        pytest.raises(StorageError) as excinfo,
    ):
        await upload_file("k", src, MagicMock(), normalize=False, verify=False)

    assert opener.call_count == len(_ops_seam._GATEWAY_NO_ROUTE_RETRY_DELAYS) + 1
    assert sleeps == list(_ops_seam._GATEWAY_NO_ROUTE_RETRY_DELAYS)
    assert isinstance(excinfo.value, StorageGatewayNoRouteError)
    assert excinfo.value.http_status == 404
    assert len(_failure_events(storage_events)) == 1


@pytest.mark.parametrize("factor", [0.5, 1.5])
async def test_retry_delays_are_scaled_by_jitter(src, monkeypatch, factor) -> None:
    recorded: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded.append(delay)

    monkeypatch.setattr("application_sdk.storage._ops_seam._retry_sleep", fake_sleep)
    _pin_spread(monkeypatch, factor)
    opener = _writer_factory([_GATEWAY_NO_ROUTE, _GATEWAY_NO_ROUTE, None])
    with patch("application_sdk.storage.ops.obstore.open_writer_async", opener):
        await upload_file("k", src, MagicMock(), normalize=False, verify=False)

    assert recorded == [5.0 * factor, 10.0 * factor]


def test_storage_error_for_classifies_gateway_no_route() -> None:
    err = ops._storage_error_for(RuntimeError(_GATEWAY_NO_ROUTE), "k", "Failed")

    assert isinstance(err, StorageGatewayNoRouteError)
    assert err.code == "DEPENDENCY_UNAVAILABLE_STORAGE_GATEWAY_NO_ROUTE"
    assert err.error_code is STORAGE_GATEWAY_NO_ROUTE
    assert STORAGE_GATEWAY_NO_ROUTE.code == "AAF-STR-012"
    assert str(err).startswith("[AAF-STR-012] ")
    assert err.http_status == 404
    assert err.suggested_action


def test_storage_error_for_leaves_plain_404_generic() -> None:
    err = ops._storage_error_for(RuntimeError(_PLAIN_NOT_FOUND), "k", "Failed")

    assert type(err) is StorageError


def test_gateway_no_route_is_not_a_missing_key() -> None:
    assert ops._is_not_found(RuntimeError(_GATEWAY_NO_ROUTE)) is False
    assert ops._is_not_found(FileNotFoundError(_PLAIN_NOT_FOUND)) is True


_READ_PATHS = pytest.mark.parametrize(
    ("call", "target"),
    [
        (lambda: ops.exists("k", MagicMock(), normalize=False), "head_async"),
        (lambda: ops.get_file_meta("k", MagicMock(), normalize=False), "head_async"),
        (lambda: ops._get_bytes("k", MagicMock(), normalize=False), "get_async"),
        (lambda: ops._put("k", b"x", MagicMock(), normalize=False), "put_async"),
        (lambda: ops.delete("k", MagicMock(), normalize=False), "delete_async"),
    ],
    ids=["exists", "get_file_meta", "_get_bytes", "_put", "delete"],
)


@_READ_PATHS
async def test_request_path_raises_gateway_no_route_instead_of_absent(
    call, target, sleeps
) -> None:
    failing = AsyncMock(side_effect=RuntimeError(_GATEWAY_NO_ROUTE))
    with (
        patch(f"application_sdk.storage.ops.obstore.{target}", failing),
        pytest.raises(StorageGatewayNoRouteError),
    ):
        await call()

    assert failing.await_count == len(_ops_seam._GATEWAY_NO_ROUTE_RETRY_DELAYS) + 1
    assert sleeps == list(_ops_seam._GATEWAY_NO_ROUTE_RETRY_DELAYS)


@_READ_PATHS
async def test_request_path_recovers_after_transient_gateway_no_route(
    call, target, sleeps
) -> None:
    head_meta = {"size": 1, "e_tag": "e"}
    get_result = MagicMock()
    get_result.bytes_async = AsyncMock(return_value=b"x")
    ok = {"head_async": head_meta, "get_async": get_result}.get(target)
    flaky = AsyncMock(side_effect=[RuntimeError(_GATEWAY_NO_ROUTE), ok])
    with patch(f"application_sdk.storage.ops.obstore.{target}", flaky):
        await call()

    assert flaky.await_count == 2
    assert sleeps == [5.0]


async def test_post_upload_head_rides_out_gateway_no_route(src, sleeps) -> None:
    """A no-route 404 on the readback HEAD no longer fails a finished upload
    (which made Temporal re-upload the whole file)."""
    head = AsyncMock(
        side_effect=[RuntimeError(_GATEWAY_NO_ROUTE), {"size": 7, "e_tag": "e"}]
    )
    with (
        patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            _writer_factory([None]),
        ),
        patch("application_sdk.storage.ops.obstore.head_async", head),
        patch("application_sdk.storage.ops.obstore.put_async", AsyncMock()),
    ):
        await upload_file("k", src, MagicMock(), normalize=False, verify=True)

    assert head.await_count == 2
    assert sleeps == [5.0]


async def test_sidecar_put_rides_out_gateway_no_route(src, sleeps) -> None:
    """The integrity sidecar write used to swallow a no-route 404, silently
    losing the sidecar. It now retries and lands."""
    put = AsyncMock(side_effect=[RuntimeError(_GATEWAY_NO_ROUTE), None])
    with (
        patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            _writer_factory([None]),
        ),
        patch("application_sdk.storage.ops.obstore.put_async", put),
    ):
        await upload_file(
            "k", src, MagicMock(), normalize=False, verify=False, write_sidecar=True
        )

    assert put.await_count == 2
    assert put.await_args.args[1] == "k.sha256"
    assert sleeps == [5.0]


async def test_download_rides_out_gateway_no_route(tmp_path, sleeps) -> None:
    get_result = MagicMock()
    get_result.meta = {"size": 7}

    async def _stream(**_kw):
        yield b"payload"

    get_result.stream = MagicMock(side_effect=lambda **kw: _stream(**kw))
    get = AsyncMock(side_effect=[RuntimeError(_GATEWAY_NO_ROUTE), get_result])
    with patch("application_sdk.storage.ops.obstore.get_async", get):
        await ops.download_file(
            "k", tmp_path / "out.bin", MagicMock(), normalize=False, verify=False
        )

    assert get.await_count == 2
    assert (tmp_path / "out.bin").read_bytes() == b"payload"
    assert sleeps == [5.0]


async def test_listing_restarts_after_gateway_no_route(sleeps) -> None:
    """A retried listing starts over, so a page from the failed attempt is
    never duplicated in the result."""
    calls = {"n": 0}

    async def _pages():
        yield [{"path": "a", "size": 1, "e_tag": None}]
        if calls["n"] == 1:
            raise RuntimeError(_GATEWAY_NO_ROUTE)
        yield [{"path": "b", "size": 1, "e_tag": None}]

    def _list(*_a, **_kw):
        calls["n"] += 1
        return _pages()

    with patch("application_sdk.storage.ops.obstore.list", _list):
        items = await ops._list_items(MagicMock(), "p", include_markers=True)

    assert [i[0] for i in items] == ["a", "b"]
    assert calls["n"] == 2
    assert sleeps == [5.0]


async def test_marker_head_probe_does_not_read_exhausted_gateway_404_as_absent(
    sleeps,
) -> None:
    """A gateway 404 that outlasts the retries is the gateway, not the key, even
    when obstore types it as not-found."""
    head = AsyncMock(side_effect=FileNotFoundError(_GATEWAY_NO_ROUTE))
    with patch("application_sdk.storage.ops.obstore.head_async", head):
        assert await _ops_listing._head_not_found(MagicMock(), "p") is False

    assert head.await_count == len(_ops_seam._GATEWAY_NO_ROUTE_RETRY_DELAYS) + 1


async def test_marker_list_probe_rides_out_gateway_no_route(sleeps) -> None:
    calls = {"n": 0}

    async def _pages():
        if calls["n"] == 1:
            raise RuntimeError(_GATEWAY_NO_ROUTE)
        yield [{"path": "p/child", "size": 1}]

    def _list(*_a, **_kw):
        calls["n"] += 1
        return _pages()

    with patch("application_sdk.storage.ops.obstore.list", _list):
        assert await _ops_listing._lists_under_itself(MagicMock(), "p") is True

    assert calls["n"] == 2
    assert sleeps == [5.0]


async def test_cloud_store_get_bytes_rides_out_gateway_no_route(sleeps) -> None:
    """``CloudStore.get_bytes`` reads through the seam, not obstore directly."""
    from obstore.store import MemoryStore

    from application_sdk.storage.cloud import CloudStore

    get_result = MagicMock()
    get_result.bytes_async = AsyncMock(return_value=b"x")
    flaky = AsyncMock(side_effect=[RuntimeError(_GATEWAY_NO_ROUTE), get_result])
    with patch("application_sdk.storage.ops.obstore.get_async", flaky):
        data = await CloudStore(MemoryStore(), provider="memory").get_bytes("k")

    assert data == b"x"
    assert flaky.await_count == 2
    assert sleeps == [5.0]


async def test_cloud_store_get_bytes_exhausted_gateway_404_is_not_missing(
    sleeps,
) -> None:
    """An exhausted retry is the gateway leaf, never ``StorageNotFoundError``."""
    from obstore.store import MemoryStore

    from application_sdk.storage.cloud import CloudStore

    failing = AsyncMock(side_effect=RuntimeError(_GATEWAY_NO_ROUTE))
    with (
        patch("application_sdk.storage.ops.obstore.get_async", failing),
        pytest.raises(StorageGatewayNoRouteError),
    ):
        await CloudStore(MemoryStore(), provider="memory").get_bytes("k")


async def test_get_bytes_reads_the_body_without_blocking_the_loop() -> None:
    """The body comes from ``bytes_async``; the sync accessor is never called."""
    from obstore.store import MemoryStore

    from application_sdk.storage.cloud import CloudStore

    get_result = MagicMock()
    get_result.bytes.side_effect = AssertionError("sync body read blocks the loop")
    get_result.bytes_async = AsyncMock(return_value=b"x")
    with patch(
        "application_sdk.storage.ops.obstore.get_async",
        AsyncMock(return_value=get_result),
    ):
        assert await ops._get_bytes("k", MemoryStore(), normalize=False) == b"x"
        assert await CloudStore(MemoryStore(), provider="memory").get_bytes("k") == b"x"
    get_result.bytes.assert_not_called()
