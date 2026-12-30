"""A store that refused or failed a request never reads as "object missing".

obstore quotes the object key, the URL and the response body in its error text,
so a key or a request id that contains ``404`` must not decide the verdict. The
requests go through a real S3 client to a local HTTP server.
"""

from __future__ import annotations

import socket
import socketserver
import threading
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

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

_KEY = "runs/a404b/data.json"


def _error(code: str) -> str:
    return f"<Error><Code>{code}</Code><RequestId>404</RequestId></Error>"


def _delete_result(code: str, message: str) -> str:
    return (
        f"<DeleteResult><Error><Key>{_KEY}</Key><Code>{code}</Code>"
        f"<Message>{message}</Message></Error></DeleteResult>"
    )


_LISTING = (
    "<ListBucketResult><Name>b</Name><IsTruncated>false</IsTruncated><Contents>"
    f"<Key>{_KEY}</Key><LastModified>2026-01-01T00:00:00.000Z</LastModified>"
    "<ETag>e</ETag><Size>1</Size></Contents></ListBucketResult>"
)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    status = 200
    body = ""

    def server_bind(self) -> None:
        """Skip ``HTTPServer``'s reverse DNS lookup of the bound address."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _reply(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        listing = self.command == "GET" and "list-type=2" in self.path
        body = (_LISTING if listing else self.server.body).encode()
        self.send_response(200 if listing else self.server.status)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = _reply


@pytest.fixture
def server() -> Iterator[_Server]:
    with _Server(("127.0.0.1", 0), _Handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        yield srv
        srv.shutdown()
        thread.join()


def _s3_store(port: int) -> S3Store:
    return S3Store(
        "b",
        endpoint=f"http://127.0.0.1:{port}",
        region="us-east-1",
        access_key_id="test",
        secret_access_key="test",
        client_options={"allow_http": True},
        retry_config={"max_retries": 0, "retry_timeout": timedelta(seconds=30)},
    )


@pytest.fixture
def s3(server: _Server) -> S3Store:
    return _s3_store(server.server_port)


_Op = Callable[[S3Store, Path], Awaitable[object]]
_OPS: dict[str, _Op] = {
    "exists": lambda store, _: exists(_KEY, store=store),
    "get_file_meta": lambda store, _: get_file_meta(_KEY, store=store),
    "get_bytes": lambda store, _: get_bytes(_KEY, store=store),
    "delete": lambda store, _: delete(_KEY, store=store),
    "delete_prefix": lambda store, _: delete_prefix("runs/a404b/", store=store),
    "download_file": lambda store, tmp: download_file(
        _KEY, local_path=tmp / "out", store=store
    ),
    "download_file_chunked": lambda store, tmp: download_file_chunked(
        _KEY, local_path=tmp / "out", store=store
    ),
}


@pytest.mark.parametrize("op", _OPS.values(), ids=_OPS.keys())
@pytest.mark.parametrize(
    ("status", "code"), [(403, "AccessDenied"), (500, "InternalError")]
)
async def test_a_refused_or_failed_request_raises(
    server: _Server, s3: S3Store, tmp_path: Path, op: _Op, status: int, code: str
) -> None:
    server.status, server.body = status, _error(code)
    with pytest.raises(StorageError) as raised:
        await op(s3, tmp_path)
    assert not isinstance(raised.value, StorageNotFoundError)


@pytest.mark.parametrize("op", ["exists", "get_file_meta", "get_bytes"])
async def test_an_unreachable_store_raises(tmp_path: Path, op: str) -> None:
    """No response, so no status: the key in the URL is the only ``404``."""
    with socket.socket() as bound_but_not_listening:
        bound_but_not_listening.bind(("127.0.0.1", 0))
        store = _s3_store(bound_but_not_listening.getsockname()[1])
        with pytest.raises(StorageError):
            await _OPS[op](store, tmp_path)


async def test_a_per_key_delete_refusal_raises(server: _Server, s3: S3Store) -> None:
    """S3 answers a bulk delete 200 and puts each refusal in the body."""
    server.body = _delete_result("AccessDenied", "Access Denied")
    with pytest.raises(StorageError):
        await delete(_KEY, store=s3)


async def test_a_missing_object_still_reads_as_missing(
    server: _Server, s3: S3Store, tmp_path: Path
) -> None:
    server.status, server.body = 404, _error("NoSuchKey")
    assert await exists(_KEY, store=s3) is False
    assert await get_file_meta(_KEY, store=s3) is None
    assert await get_bytes(_KEY, store=s3) is None
    assert await delete(_KEY, store=s3) is False
    for op in ("download_file", "download_file_chunked"):
        with pytest.raises(StorageNotFoundError):
            await _OPS[op](s3, tmp_path)


async def test_a_per_key_no_such_key_still_reads_as_missing(
    server: _Server, s3: S3Store
) -> None:
    server.body = _delete_result("NoSuchKey", "The specified key does not exist.")
    assert await delete(_KEY, store=s3) is False
