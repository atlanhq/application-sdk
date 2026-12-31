"""A store that refused or failed a request never reads as "object missing".

obstore quotes the object key, the URL and the response body in its error text,
so a key or a request id that contains ``404`` must not decide the verdict. The
requests go through a real S3 client to a loopback server.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from obstore.store import S3Store

from application_sdk.storage.batch import delete_prefix
from application_sdk.storage.chunked import download_file_chunked
from application_sdk.storage.errors import StorageError, StorageNotFoundError
from application_sdk.storage.ops import (
    delete,
    download_file,
    exists,
    get_bytes,
    get_file_meta,
)
from application_sdk.testing.fake_source import FakeRequest, HttpFakeSource

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])

_PREFIX = "runs/a404b"
_KEY = f"{_PREFIX}/data.json"
_LISTING = (
    "<ListBucketResult><Name>b</Name><IsTruncated>false</IsTruncated><Contents>"
    f"<Key>{_KEY}</Key><LastModified>2026-01-01T00:00:00.000Z</LastModified>"
    "<ETag>e</ETag><Size>1</Size></Contents></ListBucketResult>"
)


def _error(code: str, message: str = "") -> str:
    return (
        f"<Error><Code>{code}</Code><Message>{message}</Message>"
        "<RequestId>404</RequestId></Error>"
    )


def _delete_result(code: str, message: str, key: str = _KEY) -> str:
    return (
        f"<DeleteResult><Error><Key>{key}</Key><Code>{code}</Code>"
        f"<Message>{message}</Message></Error></DeleteResult>"
    )


class _FakeS3:
    """Lists one key, has no root marker, and gives every other request ``reply``."""

    def __init__(self) -> None:
        self.reply: tuple[int, str] = (200, "")
        self.methods: list[str] = []

    def answer(self, request: FakeRequest) -> tuple[int, str]:
        self.methods.append(request.method)
        if "list-type" in request.params:
            return 200, _LISTING
        if request.path == f"/b/{_PREFIX}":
            return 404, ""
        return self.reply


def _s3_store(endpoint: str) -> S3Store:
    return S3Store(
        "b",
        endpoint=endpoint,
        region="us-east-1",
        access_key_id="test-access-key",
        secret_access_key="test-secret-key",
        client_options={"allow_http": True, "pool_max_idle_per_host": "0"},
        retry_config={"max_retries": 0, "retry_timeout": timedelta(seconds=30)},
    )


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[_FakeS3, S3Store]]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    bucket = _FakeS3()
    source = HttpFakeSource(default_content_type="application/xml")
    source.route(r"/b(/.*)?", bucket.answer, methods=("GET", "HEAD", "POST"))
    with source:
        yield bucket, _s3_store(source.base_url)


_Op = Callable[[S3Store, Path], Awaitable[object]]
_OPS: dict[str, _Op] = {
    "exists": lambda store, _: exists(_KEY, store=store),
    "get_file_meta": lambda store, _: get_file_meta(_KEY, store=store),
    "get_bytes": lambda store, _: get_bytes(_KEY, store=store),
    "delete": lambda store, _: delete(_KEY, store=store),
    "download_file": lambda store, tmp: download_file(
        _KEY, local_path=tmp / "out", store=store
    ),
    "chunked_head": lambda store, tmp: download_file_chunked(
        _KEY, local_path=tmp / "out", store=store
    ),
    "chunked_get": lambda store, tmp: download_file_chunked(
        _KEY, local_path=tmp / "out", store=store, file_size=10, chunk_size_bytes=5
    ),
}
_REFUSALS = pytest.mark.parametrize(
    "reply",
    [
        (
            403,
            _error(
                "InvalidAccessKeyId",
                "The AWS Access Key Id you provided does not exist in our records.",
            ),
        ),
        (500, _error("InternalError")),
    ],
    ids=["refused", "failed"],
)


@pytest.mark.parametrize("op", _OPS.values(), ids=_OPS.keys())
@_REFUSALS
async def test_a_refused_or_failed_request_raises(
    s3: tuple[_FakeS3, S3Store], tmp_path: Path, op: _Op, reply: tuple[int, str]
) -> None:
    bucket, store = s3
    bucket.reply = reply
    with pytest.raises(StorageError) as raised:
        await op(store, tmp_path)
    assert not isinstance(raised.value, StorageNotFoundError)


@_REFUSALS
async def test_a_refused_bulk_delete_raises(
    s3: tuple[_FakeS3, S3Store], reply: tuple[int, str]
) -> None:
    bucket, store = s3
    bucket.reply = reply
    with pytest.raises(StorageError):
        await delete_prefix(f"{_PREFIX}/", store=store)
    assert bucket.methods == ["GET", "HEAD", "POST"]


@pytest.mark.parametrize("op", ["exists", "get_file_meta", "get_bytes"])
async def test_an_unreachable_store_raises(tmp_path: Path, op: str) -> None:
    """No response, so no status: the key in the URL is the only ``404``."""
    with HttpFakeSource() as stopped:
        endpoint = stopped.base_url
    with pytest.raises(StorageError):
        await _OPS[op](_s3_store(endpoint), tmp_path)


@pytest.mark.parametrize(
    "key", [_KEY, "runs/not found/data.json", "runs/(code: NoSuchKey)/data.json"]
)
async def test_a_per_key_delete_refusal_raises(
    s3: tuple[_FakeS3, S3Store], key: str
) -> None:
    """S3 answers a bulk delete 200 and puts each refusal in the body."""
    bucket, store = s3
    bucket.reply = (200, _delete_result("AccessDenied", "Access Denied", key))
    with pytest.raises(StorageError):
        await delete(key, store=store)


async def test_a_missing_credential_file_is_not_a_missing_object(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The client says "No such file or directory" about its token file."""
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("AWS_ROLE_ARN", "arn:aws:iam::123456789012:role/example")
    store = S3Store("b", region="us-east-1", retry_config={"max_retries": 0})
    with pytest.raises(StorageError, match="Failed to check existence") as raised:
        await exists("runs/data.json", store=store)
    assert "token file" in str(raised.value.__cause__)


async def test_a_missing_object_still_reads_as_missing(
    s3: tuple[_FakeS3, S3Store], tmp_path: Path
) -> None:
    bucket, store = s3
    bucket.reply = (404, _error("NoSuchKey"))
    assert await exists(_KEY, store=store) is False
    assert await get_file_meta(_KEY, store=store) is None
    assert await get_bytes(_KEY, store=store) is None
    assert await delete(_KEY, store=store) is False
    for op in ("download_file", "chunked_head", "chunked_get"):
        with pytest.raises(StorageNotFoundError):
            await _OPS[op](store, tmp_path)


@pytest.mark.parametrize("message", ["The specified key does not exist.", ""])
async def test_a_per_key_no_such_key_still_reads_as_missing(
    s3: tuple[_FakeS3, S3Store], message: str
) -> None:
    bucket, store = s3
    bucket.reply = (200, _delete_result("NoSuchKey", message))
    assert await delete(_KEY, store=store) is False
