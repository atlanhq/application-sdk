"""``list_folders``: the names of the folders directly under a prefix, one level.

The in-memory and local stores prove the result. The S3 tests prove the cost:
a loopback S3 endpoint that answers ``ListObjectsV2`` the way S3 does records
every request the SDK sends and every key it has to serve, so a listing that
read the keys inside the folders would show up there.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape

import pytest
from obstore.store import MemoryStore, S3Store

from application_sdk import constants
from application_sdk.storage import list_folders, list_keys
from application_sdk.storage.batch import _first_nested_object
from application_sdk.storage.errors import (
    ObjectStoreNotProvidedError,
    StorageError,
)
from application_sdk.storage.factory import create_local_store
from application_sdk.storage.ops import _put

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])

_CONNECTOR = "state/default/snowflake/"


async def _fill(store, keys: list[str]) -> None:
    for key in keys:
        await _put(key, b"x", store, normalize=False)


@pytest.fixture(params=["memory", "local"])
def any_store(request, tmp_path: Path):
    """Each store the SDK's tests run on: in-memory and local filesystem."""
    if request.param == "memory":
        return MemoryStore()
    return create_local_store(tmp_path / "store")


class TestListFolders:
    async def test_one_name_per_folder_however_deep_it_is(self, any_store) -> None:
        await _fill(
            any_store,
            [
                f"{_CONNECTOR}1/publish-cache-v2/blue/table/part-0.parquet",
                f"{_CONNECTOR}1/publish-cache-v2/blue/table/part-1.parquet",
                f"{_CONNECTOR}1/pointer.json",
                f"{_CONNECTOR}1_01a1/pointer.json",
                f"{_CONNECTOR}2/publish-cache-v2/green/column/part-0.parquet",
            ],
        )
        names = await list_folders(_CONNECTOR, store=any_store)
        assert names == ["1", "1_01a1", "2"]

    async def test_a_file_directly_under_the_prefix_is_not_a_folder(
        self, any_store
    ) -> None:
        await _fill(any_store, [f"{_CONNECTOR}1/a.json", f"{_CONNECTOR}pointer.json"])
        assert await list_folders(_CONNECTOR, store=any_store) == ["1"]

    async def test_a_prefix_with_only_files_has_no_folders(self, any_store) -> None:
        await _fill(any_store, [f"{_CONNECTOR}a.json", f"{_CONNECTOR}b.json"])
        assert await list_folders(_CONNECTOR, store=any_store) == []

    async def test_a_missing_prefix_has_no_folders(self, any_store) -> None:
        await _fill(any_store, ["other/1/a.json"])
        assert await list_folders(_CONNECTOR, store=any_store) == []

    async def test_an_empty_store_has_no_folders(self, any_store) -> None:
        assert await list_folders(_CONNECTOR, store=any_store) == []
        assert await list_folders(store=any_store) == []

    @pytest.mark.parametrize("normalize", [True, False])
    async def test_trailing_slash_does_not_change_the_result(
        self, any_store, normalize: bool
    ) -> None:
        await _fill(any_store, [f"{_CONNECTOR}1/a.json", f"{_CONNECTOR}2/a.json"])
        with_slash = await list_folders(
            _CONNECTOR, store=any_store, normalize=normalize
        )
        without_slash = await list_folders(
            _CONNECTOR.rstrip("/"), store=any_store, normalize=normalize
        )
        assert with_slash == without_slash == ["1", "2"]

    async def test_a_folder_named_as_a_prefix_of_another_stays_separate(
        self, any_store
    ) -> None:
        await _fill(
            any_store,
            [
                f"{_CONNECTOR}1/a.json",
                f"{_CONNECTOR}12/a.json",
                f"{_CONNECTOR}12/deep/b.json",
            ],
        )
        assert await list_folders(_CONNECTOR, store=any_store) == ["1", "12"]
        assert await list_folders(f"{_CONNECTOR}1", store=any_store) == []
        assert await list_folders(f"{_CONNECTOR}12", store=any_store) == ["deep"]

    async def test_a_sibling_that_shares_the_prefix_text_is_not_listed(
        self, any_store
    ) -> None:
        await _fill(
            any_store,
            ["state/default/snowflake/1/a", "state/default/snowflake_old/9/a"],
        )
        assert await list_folders("state/default/snowflake", store=any_store) == ["1"]

    async def test_empty_prefix_lists_the_top_level_folders(self, any_store) -> None:
        await _fill(any_store, ["root.json", "artifacts/a.json", "state/x/y.json"])
        assert await list_folders(store=any_store) == ["artifacts", "state"]

    async def test_names_are_sorted(self, any_store) -> None:
        await _fill(any_store, [f"{_CONNECTOR}{name}/a" for name in ("b", "10", "a")])
        assert await list_folders(_CONNECTOR, store=any_store) == ["10", "a", "b"]

    async def test_a_workflow_local_path_is_normalised_like_list_keys(
        self, any_store
    ) -> None:
        await _fill(any_store, ["artifacts/run/raw/a.json"])
        staged = f"{constants.TEMPORARY_PATH}/artifacts/run"
        assert await list_keys(staged, store=any_store) == ["artifacts/run/raw/a.json"]
        assert await list_folders(staged, store=any_store) == ["raw"]

    async def test_normalize_false_uses_the_prefix_as_given(self, any_store) -> None:
        await _fill(any_store, ["artifacts/run/raw/a.json"])
        names = await list_folders("artifacts/run/", store=any_store, normalize=False)
        assert names == ["raw"]

    async def test_more_folders_than_one_store_page(self, store) -> None:
        expected = sorted(f"{n}" for n in range(1500))
        await _fill(store, [f"{_CONNECTOR}{name}/pointer.json" for name in expected])
        assert await list_folders(_CONNECTOR, store=store) == expected


class TestStoreResolution:
    async def test_no_store_and_no_infrastructure_raises(self) -> None:
        with pytest.raises(ObjectStoreNotProvidedError):
            await list_folders(_CONNECTOR)

    async def test_no_store_uses_the_infrastructure_store(self, store) -> None:
        from application_sdk.infrastructure.context import (
            InfrastructureContext,
            set_infrastructure,
        )

        await _fill(store, [f"{_CONNECTOR}1/a.json"])
        set_infrastructure(InfrastructureContext(storage=store))
        assert await list_folders(_CONNECTOR) == ["1"]

    async def test_a_bound_store_is_unwrapped(self, store) -> None:
        from application_sdk.storage.ops import BoundStore

        await _fill(store, [f"{_CONNECTOR}1/a.json"])
        assert await list_folders(_CONNECTOR, store=BoundStore(store)) == ["1"]


_GATEWAY_NO_ROUTE_BODY = b'{"message":"no Route matched with those values"}'
_ACCESS_DENIED_BODY = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"
)


class _FakeS3:
    """A bucket that answers ``ListObjectsV2`` as S3 does, *page_size* entries a page.

    ``requests`` holds the query of each listing request and ``served_keys``
    every object key the bucket sent back. ``failures`` are ``(status, body)``
    answers given, in order, before the bucket starts to list. With
    ``ignore_delimiter`` it answers as a proxy that drops the ``delimiter``
    parameter would: every key below the prefix, and no common prefixes.
    """

    def __init__(self, keys: list[str], page_size: int) -> None:
        self.keys = sorted(keys)
        self.page_size = page_size
        self.requests: list[dict[str, str]] = []
        self.served_keys: list[str] = []
        self.failures: list[tuple[int, bytes]] = []
        self.ignore_delimiter = False

    def _entries(self, prefix: str, delimiter: str) -> list[tuple[str, str]]:
        entries: dict[str, str] = {}
        for key in self.keys:
            if not key.startswith(prefix):
                continue
            head, found, _ = key[len(prefix) :].partition(delimiter or "\0")
            if found:
                entries[prefix + head + delimiter] = "CommonPrefixes"
            else:
                entries[key] = "Contents"
        return sorted(entries.items())

    def answer(self, query: dict[str, str]) -> tuple[int, bytes]:
        self.requests.append(query)
        if self.failures:
            return self.failures.pop(0)
        delimiter = "" if self.ignore_delimiter else query.get("delimiter", "")
        entries = self._entries(query.get("prefix", ""), delimiter)
        start = int(query.get("continuation-token", "0"))
        page = entries[start : start + self.page_size]
        truncated = start + self.page_size < len(entries)
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
            f"<Name>bucket</Name><Prefix>{escape(query.get('prefix', ''))}</Prefix>",
            f"<KeyCount>{len(page)}</KeyCount><MaxKeys>{self.page_size}</MaxKeys>",
            f"<IsTruncated>{str(truncated).lower()}</IsTruncated>",
        ]
        if truncated:
            parts.append(
                f"<NextContinuationToken>{start + self.page_size}"
                "</NextContinuationToken>"
            )
        for name, kind in page:
            if kind == "CommonPrefixes":
                parts.append(
                    f"<CommonPrefixes><Prefix>{escape(name)}</Prefix></CommonPrefixes>"
                )
            else:
                self.served_keys.append(name)
                parts.append(
                    f"<Contents><Key>{escape(name)}</Key>"
                    "<LastModified>2026-01-01T00:00:00.000Z</LastModified>"
                    '<ETag>"e"</ETag><Size>1</Size></Contents>'
                )
        parts.append("</ListBucketResult>")
        return 200, "".join(parts).encode()


@pytest.fixture
def s3() -> Iterator[tuple[_FakeS3, S3Store]]:
    """A loopback S3 endpoint and an ``S3Store`` that talks to it."""
    bucket = _FakeS3(
        [
            f"{_CONNECTOR}1/publish-cache-v2/blue/table/part-0.parquet",
            f"{_CONNECTOR}1/publish-cache-v2/blue/table/part-1.parquet",
            f"{_CONNECTOR}1_01a1/pointer.json",
            f"{_CONNECTOR}2/publish-cache-v2/green/column/part-0.parquet",
            f"{_CONNECTOR}3/pointer.json",
            f"{_CONNECTOR}pointer.json",
        ],
        page_size=2,
    )

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            raw = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            status, body = bucket.answer({name: v[0] for name, v in raw.items()})
            self.send_response(status)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield (
            bucket,
            S3Store(
                "bucket",
                endpoint=f"http://127.0.0.1:{server.server_port}",
                region="us-east-1",
                access_key_id="test-access-key",
                secret_access_key="test-secret-key",
                virtual_hosted_style_request=False,
                client_options={"allow_http": True},
            ),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class TestListFoldersOnS3:
    async def test_the_keys_inside_the_folders_are_never_listed(self, s3) -> None:
        """Four folders hold five keys; the bucket serves only the one key that
        sits directly under the prefix, and no request asks for more than one
        level."""
        bucket, store = s3
        names = await list_folders(_CONNECTOR, store=store)

        assert names == ["1", "1_01a1", "2", "3"]
        assert bucket.served_keys == [f"{_CONNECTOR}pointer.json"]
        assert [request["delimiter"] for request in bucket.requests] == ["/"] * 3
        assert {request["prefix"] for request in bucket.requests} == {_CONNECTOR}

    async def test_a_result_longer_than_one_page_is_read_to_the_end(self, s3) -> None:
        """Five entries at two a page: three requests, each from where the last
        one stopped."""
        bucket, store = s3
        names = await list_folders(_CONNECTOR, store=store)

        assert names == ["1", "1_01a1", "2", "3"]
        tokens = [request.get("continuation-token") for request in bucket.requests]
        assert tokens == [None, "2", "4"]

    async def test_a_gateway_without_routes_is_retried(self, s3, monkeypatch) -> None:
        """The blobstorage gateway's transient ``404 no Route matched`` is not
        read as an empty prefix: the listing is sent again."""
        delays: list[float] = []

        async def _record(delay: float) -> None:
            delays.append(delay)

        monkeypatch.setattr("application_sdk.storage._ops_seam._retry_sleep", _record)
        bucket, store = s3
        bucket.failures = [(404, _GATEWAY_NO_ROUTE_BODY)]

        assert await list_folders(_CONNECTOR, store=store) == ["1", "1_01a1", "2", "3"]
        assert len(delays) == 1

    async def test_a_store_failure_is_a_storage_error(self, s3) -> None:
        bucket, store = s3
        bucket.failures = [(403, _ACCESS_DENIED_BODY)]

        with pytest.raises(StorageError, match="Failed to list folders"):
            await list_folders(_CONNECTOR, store=store)

    async def test_a_store_that_ignores_the_delimiter_is_a_storage_error(
        self, s3
    ) -> None:
        """A proxy that drops ``delimiter`` returns every key and no folders:
        that is raised, not read as a prefix with no folders."""
        bucket, store = s3
        bucket.ignore_delimiter = True

        with pytest.raises(StorageError, match="ignored the '/' delimiter"):
            await list_folders(_CONNECTOR, store=store)

    async def test_an_unnormalised_bare_prefix_stays_segment_bounded(self, s3) -> None:
        """With ``normalize=False`` and no trailing slash, obstore still sends
        the prefix with its ``/``, so a sibling that shares the text
        (``snowflake_old``) is not listed and no empty name appears."""
        bucket, store = s3
        bucket.keys = sorted(
            [f"{_CONNECTOR}1/a.json", "state/default/snowflake_old/9/b.json"]
        )

        names = await list_folders(_CONNECTOR.rstrip("/"), store=store, normalize=False)

        assert names == ["1"]
        assert {request["prefix"] for request in bucket.requests} == {_CONNECTOR}


class TestFirstNestedObject:
    def test_keys_directly_under_the_prefix_are_not_nested(self) -> None:
        assert _first_nested_object("a/b/", ["a/b/x.json", "a/b/y"]) is None

    def test_a_key_two_levels_down_is_nested(self) -> None:
        assert _first_nested_object("a/b/", ["a/b/x.json", "a/b/c/d"]) == "a/b/c/d"

    def test_a_prefix_without_its_slash_matches_whole_segments(self) -> None:
        assert _first_nested_object("a/b", ["a/b/c/d"]) == "a/b/c/d"
        assert _first_nested_object("a/b", ["a/bc/d"]) is None

    def test_the_marker_for_the_prefix_itself_is_not_evidence(self) -> None:
        """An S3 ``a/b/`` marker lists as ``a/b``, outside the prefix."""
        assert _first_nested_object("a/b/", ["a/b"]) is None

    def test_an_empty_prefix_checks_from_the_root(self) -> None:
        assert _first_nested_object("", ["top.json"]) is None
        assert _first_nested_object("", ["a/top.json"]) == "a/top.json"
