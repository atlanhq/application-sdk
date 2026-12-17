"""``list_folders``: the names of the folders directly under a prefix, one level.

The in-memory and local stores prove the result. The S3 tests prove the cost:
a loopback S3 endpoint that answers ``ListObjectsV2`` the way S3 does records
every request the SDK sends and every key it has to serve, so a listing that
read the keys inside the folders would show up there.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from obstore.store import S3Store

from application_sdk import constants
from application_sdk.storage import delete_prefix, list_folders, list_keys
from application_sdk.storage.batch import _first_nested_object
from application_sdk.storage.errors import (
    ObjectStoreNotProvidedError,
    StorageError,
    StorageGatewayNoRouteError,
)
from application_sdk.storage.factory import create_local_store, create_memory_store
from application_sdk.storage.ops import BoundStore, _put
from application_sdk.testing.fake_source import FakeRequest, HttpFakeSource

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"])

_CONNECTOR = "state/default/snowflake/"


async def _fill(store, keys: list[str]) -> None:
    for key in keys:
        await _put(key, b"x", store, normalize=False)


@pytest.fixture(params=["memory", "local"])
def any_store(request, tmp_path: Path):
    """Each store the SDK's tests run on: in-memory and local filesystem."""
    if request.param == "memory":
        return create_memory_store()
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

    async def test_a_workflow_local_path_is_normalised_like_list_keys(
        self, any_store
    ) -> None:
        await _fill(any_store, ["artifacts/run/raw/a.json"])
        staged = f"{constants.TEMPORARY_PATH.rstrip('/')}/artifacts/run"
        assert await list_keys(staged, store=any_store) == ["artifacts/run/raw/a.json"]
        assert await list_folders(staged, store=any_store) == ["raw"]


class TestEmptiedFolders:
    async def test_the_memory_store_forgets_a_folder_with_its_last_key(
        self, store
    ) -> None:
        await _fill(store, [f"{_CONNECTOR}1/a.json", f"{_CONNECTOR}2/a.json"])
        await delete_prefix(f"{_CONNECTOR}1", store=store)
        assert await list_folders(_CONNECTOR, store=store) == ["2"]

    async def test_the_local_store_keeps_the_emptied_directory(self, tmp_path) -> None:
        local = create_local_store(tmp_path / "store")
        await _fill(local, [f"{_CONNECTOR}1/a.json", f"{_CONNECTOR}2/a.json"])
        await delete_prefix(f"{_CONNECTOR}1", store=local)
        assert await list_folders(_CONNECTOR, store=local) == ["1", "2"]
        assert await list_keys(f"{_CONNECTOR}1", store=local) == []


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
        await _fill(store, [f"{_CONNECTOR}1/a.json"])
        assert await list_folders(_CONNECTOR, store=BoundStore(store)) == ["1"]


_GATEWAY_NO_ROUTE = (404, b'{"message":"no Route matched with those values"}')
_ACCESS_DENIED = (
    403,
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>",
)
_PAGE_SIZE = 2


class _FakeS3:
    """A bucket that answers ``ListObjectsV2`` as S3 does, two entries a page.

    ``requests`` holds the query of each listing request and ``served_keys``
    every object key the bucket sent back. ``failures`` are ``(status, body)``
    answers given, in order, before the bucket starts to list. With
    ``ignore_delimiter`` it lists like a proxy that drops the parameter.
    """

    def __init__(self, keys: list[str]) -> None:
        self.keys = sorted(keys)
        self.requests: list[dict[str, str]] = []
        self.served_keys: list[str] = []
        self.failures: list[tuple[int, bytes]] = []
        self.ignore_delimiter = False

    def _entries(self, prefix: str, delimiter: str) -> list[tuple[str, str]]:
        entries: dict[str, str] = {}
        for key in self.keys:
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            if delimiter and delimiter in rest:
                folder = prefix + rest.split(delimiter, 1)[0] + delimiter
                entries[folder] = "CommonPrefixes"
            else:
                entries[key] = "Contents"
        return sorted(entries.items())

    def answer(self, request: FakeRequest) -> tuple[int, bytes]:
        query = dict(request.params)
        self.requests.append(query)
        if self.failures:
            return self.failures.pop(0)
        delimiter = "" if self.ignore_delimiter else query.get("delimiter", "")
        entries = self._entries(query.get("prefix", ""), delimiter)
        start = int(query.get("continuation-token", "0"))
        page = entries[start : start + _PAGE_SIZE]
        truncated = start + _PAGE_SIZE < len(entries)
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
            f"<Name>bucket</Name><Prefix>{escape(query.get('prefix', ''))}</Prefix>",
            f"<KeyCount>{len(page)}</KeyCount><MaxKeys>{_PAGE_SIZE}</MaxKeys>",
            f"<IsTruncated>{str(truncated).lower()}</IsTruncated>",
        ]
        if truncated:
            parts.append(
                f"<NextContinuationToken>{start + _PAGE_SIZE}</NextContinuationToken>"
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
def s3(monkeypatch) -> Iterator[tuple[_FakeS3, S3Store]]:
    """A loopback S3 endpoint and an ``S3Store`` that talks to it."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    bucket = _FakeS3(
        [
            f"{_CONNECTOR}1/publish-cache-v2/blue/table/part-0.parquet",
            f"{_CONNECTOR}1/publish-cache-v2/blue/table/part-1.parquet",
            f"{_CONNECTOR}1_01a1/pointer.json",
            f"{_CONNECTOR}2/publish-cache-v2/green/column/part-0.parquet",
            f"{_CONNECTOR}3/pointer.json",
            f"{_CONNECTOR}pointer.json",
        ]
    )
    with HttpFakeSource(
        routes=[(r"/bucket", bucket.answer)], default_content_type="application/xml"
    ) as endpoint:
        yield (
            bucket,
            S3Store(
                "bucket",
                endpoint=endpoint.base_url,
                region="us-east-1",
                access_key_id="test-access-key",
                secret_access_key="test-secret-key",
                virtual_hosted_style_request=False,
                client_options={"allow_http": True, "pool_max_idle_per_host": "0"},
            ),
        )


@pytest.fixture
def retry_delays(monkeypatch) -> list[float]:
    """The gateway retry's backoff delays, recorded instead of slept through."""
    delays: list[float] = []

    async def _record(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("application_sdk.storage._ops_seam._retry_sleep", _record)
    return delays


class TestListFoldersOnS3:
    async def test_the_keys_inside_the_folders_are_never_listed(self, s3) -> None:
        """Four folders hold five keys: the bucket serves only the key beside them, over three one-level pages."""
        bucket, store = s3
        names = await list_folders(_CONNECTOR, store=store)

        assert names == ["1", "1_01a1", "2", "3"]
        assert bucket.served_keys == [f"{_CONNECTOR}pointer.json"]
        assert [
            (request["prefix"], request["delimiter"]) for request in bucket.requests
        ] == [(_CONNECTOR, "/")] * 3
        tokens = [request.get("continuation-token") for request in bucket.requests]
        assert tokens == [None, str(_PAGE_SIZE), str(2 * _PAGE_SIZE)]

    async def test_a_store_that_ignores_the_delimiter_is_an_error(self, s3) -> None:
        """A proxy that drops the delimiter sends every key and no folder: that must not read as "no folders"."""
        bucket, store = s3
        bucket.ignore_delimiter = True

        with pytest.raises(StorageError, match="ignored the '/' delimiter"):
            await list_folders(_CONNECTOR, store=store)

    async def test_an_unnormalised_bare_prefix_stays_segment_bounded(self, s3) -> None:
        """With ``normalize=False`` and no trailing slash, obstore still sends the prefix with its ``/``."""
        bucket, store = s3
        bucket.keys = sorted(
            [f"{_CONNECTOR}1/a.json", "state/default/snowflake_old/9/b.json"]
        )

        names = await list_folders(_CONNECTOR.rstrip("/"), store=store, normalize=False)

        assert names == ["1"]
        assert {request["prefix"] for request in bucket.requests} == {_CONNECTOR}

    async def test_a_gateway_without_routes_is_retried(self, s3, retry_delays) -> None:
        bucket, store = s3
        bucket.failures = [_GATEWAY_NO_ROUTE]

        assert await list_folders(_CONNECTOR, store=store) == ["1", "1_01a1", "2", "3"]
        assert len(retry_delays) == 1

    async def test_a_gateway_that_never_gets_its_routes_is_an_error(
        self, s3, retry_delays
    ) -> None:
        """A gateway outage that outlasts the retries must not read as "no folders"."""
        bucket, store = s3
        bucket.failures = [_GATEWAY_NO_ROUTE] * 10

        with pytest.raises(StorageGatewayNoRouteError):
            await list_folders(_CONNECTOR, store=store)
        assert len(bucket.requests) == len(retry_delays) + 1

    async def test_a_store_failure_is_a_storage_error(self, s3) -> None:
        bucket, store = s3
        bucket.failures = [_ACCESS_DENIED]

        with pytest.raises(StorageError, match="Failed to list folders"):
            await list_folders(_CONNECTOR, store=store)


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
