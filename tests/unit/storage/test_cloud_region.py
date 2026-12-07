"""Unit tests for CloudStore's S3 bucket-region lookup.

Covers ``_lookup_bucket_region`` (exercised through the real function captured
before the autouse stub) and how the resolved region feeds S3 store creation.
"""

import asyncio
import ssl
from unittest.mock import MagicMock

import pytest
from obstore.store import MemoryStore

from application_sdk.storage import cloud as _cloud_module
from application_sdk.storage.cloud import CloudStore
from application_sdk.storage.errors import (
    StorageConfigError,
    StorageError,
)
from tests.unit.storage._cloud_support import (
    _async_return,
    _no_region_lookup,  # noqa: F401
)

_REAL_LOOKUP_BUCKET_REGION = _cloud_module._lookup_bucket_region


class TestS3RegionLookup:
    @staticmethod
    def _stub_head(monkeypatch, *, headers=None, error=None, by_host=None):
        import httpx

        seen: dict = {"urls": []}

        async def _head(_self, url, **kwargs):
            seen["urls"].append(url)
            seen.update(url=url, **kwargs)
            if error is not None:
                raise error
            if by_host is not None:
                return httpx.Response(200, headers=by_host.get(url.split("/")[2], {}))
            return httpx.Response(200, headers=headers or {})

        monkeypatch.setattr(httpx.AsyncClient, "head", _head)
        return seen

    @pytest.mark.parametrize(
        ("headers", "expected", "urls"),
        [
            (
                {"x-amz-bucket-region": "us-west-2"},
                "us-west-2",
                ["https://s3.amazonaws.com/my.bucket"],
            ),
            (
                {},
                "",
                [
                    "https://s3.amazonaws.com/my.bucket",
                    "https://s3.cn-north-1.amazonaws.com.cn/my.bucket",
                ],
            ),
        ],
    )
    async def test_lookup_reads_region_header(
        self, monkeypatch, headers, expected, urls
    ):
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        seen = self._stub_head(monkeypatch, headers=headers)
        assert await _REAL_LOOKUP_BUCKET_REGION("my.bucket") == expected
        assert seen["urls"] == urls
        assert seen["follow_redirects"] is False

    @pytest.mark.parametrize(
        ("env", "region_host", "expected"),
        [
            ({}, "s3.cn-north-1.amazonaws.com.cn", "cn-northwest-1"),
            (
                {"AWS_REGION": "us-east-1"},
                "s3.cn-north-1.amazonaws.com.cn",
                "cn-north-1",
            ),
            ({"AWS_REGION": "cn-north-1"}, "s3.amazonaws.com", "eu-west-1"),
        ],
    )
    async def test_lookup_falls_back_to_other_partition(
        self, monkeypatch, env, region_host, expected
    ):
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        seen = self._stub_head(
            monkeypatch,
            by_host={region_host: {"x-amz-bucket-region": expected}},
        )
        assert await _REAL_LOOKUP_BUCKET_REGION("b") == expected
        assert len(seen["urls"]) == 2
        assert seen["urls"][-1] == f"https://{region_host}/b"

    @pytest.mark.parametrize(
        "error", [OSError("unreachable"), RuntimeError("socket blocked")]
    )
    async def test_lookup_failure_returns_empty(self, monkeypatch, error):
        import httpx

        seen = self._stub_head(
            monkeypatch,
            error=httpx.ConnectError("unreachable")
            if isinstance(error, OSError)
            else error,
        )
        assert await _REAL_LOOKUP_BUCKET_REGION("b") == ""
        assert len(seen["urls"]) == 1

    @staticmethod
    def _regions_built(monkeypatch):
        from application_sdk import _obstore_config

        built: list[str | None] = []

        def _make(settings, **_kwargs):
            built.append(settings.region or None)
            return MemoryStore()

        monkeypatch.setattr(_obstore_config, "build_s3_store", _make)
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT", raising=False)
        return built

    async def test_blank_region_rebuilds_store_once_with_bucket_region(
        self, monkeypatch
    ):
        import asyncio

        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)

        async def _slow_lookup(_bucket):
            await asyncio.sleep(0)
            return "us-west-2"

        lookup = MagicMock(side_effect=_slow_lookup)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        await asyncio.gather(store.list("x"), store.list("y"))
        assert built == [None, "us-west-2"]
        lookup.assert_called_once_with("b")

    async def test_explicit_region_skips_lookup(self, monkeypatch):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        lookup = MagicMock(side_effect=_async_return("us-west-2"))
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b", "region": "eu-west-1"}}
        )
        await store.list("x")
        assert built == ["eu-west-1"]
        lookup.assert_not_called()

    async def test_custom_endpoint_skips_lookup(self, monkeypatch):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:9000")
        lookup = MagicMock(side_effect=_async_return("us-west-2"))
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        await store.list("x")
        assert built == [None]
        lookup.assert_not_called()

    async def test_failed_lookup_keeps_store(self, monkeypatch):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", _async_return(""))
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        before = store.store
        await store.list("x")
        assert built == [None]
        assert store.store is before

    @pytest.mark.parametrize(
        "call",
        [
            lambda store, tmp: store.get_bytes("k"),
            lambda store, tmp: store.download(prefix="p", output_dir=tmp / "out"),
            lambda store, tmp: store.list("p"),
            lambda store, tmp: store.upload(tmp / "f.bin", "k"),
            lambda store, tmp: store.upload_bytes("k", b"x"),
            lambda store, tmp: store.upload_dir(tmp / "d", "p"),
        ],
        ids=["get_bytes", "download", "list", "upload", "upload_bytes", "upload_dir"],
    )
    async def test_every_entry_point_resolves_region_first(
        self, monkeypatch, tmp_path, call
    ):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", _async_return("us-west-2"))
        (tmp_path / "f.bin").write_bytes(b"x")
        (tmp_path / "d").mkdir()
        (tmp_path / "d" / "g.bin").write_bytes(b"y")
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        try:
            await call(store, tmp_path)
        except StorageError:
            pass
        assert built == [None, "us-west-2"]

    @pytest.mark.parametrize(
        ("env", "hosts"),
        [
            (
                {"AWS_REGION": "eu-west-1"},
                ["s3.eu-west-1.amazonaws.com", "s3.cn-north-1.amazonaws.com.cn"],
            ),
            (
                {"AWS_DEFAULT_REGION": "ap-south-1"},
                ["s3.ap-south-1.amazonaws.com", "s3.cn-north-1.amazonaws.com.cn"],
            ),
            (
                {"AWS_REGION": "cn-northwest-1"},
                ["s3.cn-northwest-1.amazonaws.com.cn", "s3.amazonaws.com"],
            ),
            ({}, ["s3.amazonaws.com", "s3.cn-north-1.amazonaws.com.cn"]),
        ],
    )
    def test_lookup_uses_ambient_regional_endpoint(self, monkeypatch, env, hosts):
        from application_sdk.storage import cloud

        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert cloud._region_lookup_hosts() == hosts

    async def test_lookup_caps_each_head_at_the_total_timeout(self, monkeypatch):
        """httpx's scalar timeout is per read; a HEAD that never completes is
        still cut off at the lookup timeout, and the lookup gives up."""
        import httpx

        from application_sdk.storage import cloud

        monkeypatch.setattr(cloud, "_S3_REGION_LOOKUP_TIMEOUT_SECONDS", 0.05)
        heads: list[str] = []

        async def _hang(_self, url, **_kwargs):
            heads.append(url)
            await asyncio.Event().wait()

        monkeypatch.setattr(httpx.AsyncClient, "head", _hang)
        assert await asyncio.wait_for(_REAL_LOOKUP_BUCKET_REGION("b"), 5) == ""
        assert len(heads) == 1

    async def test_lookup_uses_sdk_ssl_context_and_proxy_env(self, monkeypatch):
        """The SDK TLS context, and the proxy from ``_proxy`` per lookup host:
        ``NO_PROXY`` applies to each host, and httpx's ``trust_env`` (which
        also reads OS proxy settings) is off."""
        import httpx

        from application_sdk.common import ssl_utils

        # Unset every spelling first: Windows env names are case-insensitive,
        # so deleting NO_PROXY after setting no_proxy would delete both.
        for scheme in ("HTTPS", "HTTP", "ALL", "NO"):
            monkeypatch.delenv(f"{scheme}_PROXY", raising=False)
            monkeypatch.delenv(f"{scheme.lower()}_proxy", raising=False)
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("https_proxy", "http://proxy.internal:3128")
        monkeypatch.setenv("no_proxy", "amazonaws.com.cn")
        sentinel = ssl.create_default_context()
        monkeypatch.setattr(ssl_utils, "get_ssl_context", lambda: sentinel)
        clients: list[dict] = []
        real_init = httpx.AsyncClient.__init__

        def _init(self, **kwargs):
            clients.append(kwargs)
            real_init(self, **{**kwargs, "verify": True})

        monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)
        self._stub_head(monkeypatch, headers={})
        await _REAL_LOOKUP_BUCKET_REGION("b")
        assert [c["proxy"] for c in clients] == ["http://proxy.internal:3128", None]
        for client_kwargs in clients:
            assert client_kwargs["verify"] is sentinel
            assert client_kwargs["trust_env"] is False
            assert client_kwargs["timeout"] == 10.0

    async def test_lookup_keeps_ssl_cert_file_trust(self, monkeypatch):
        """httpx's ``trust_env`` is off for the lookup, but a CA bundle in
        ``SSL_CERT_FILE`` is still trusted: the context is built with
        ``trust_env=True`` from the SDK's own verify setting."""
        import httpx

        from application_sdk.common import ssl_utils

        monkeypatch.setattr(ssl_utils, "get_ssl_context", lambda: True)
        built: list[dict] = []
        context = ssl.create_default_context()

        def _create(**kwargs):
            built.append(kwargs)
            return context

        monkeypatch.setattr(httpx, "create_ssl_context", _create)
        clients: list[dict] = []
        real_init = httpx.AsyncClient.__init__

        def _init(self, **kwargs):
            clients.append(kwargs)
            real_init(self, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)
        self._stub_head(monkeypatch, headers={"x-amz-bucket-region": "eu-west-1"})
        assert await _REAL_LOOKUP_BUCKET_REGION("b") == "eu-west-1"
        assert built == [{"verify": True, "trust_env": True}]
        assert clients[0]["verify"] is context

    async def test_rebuild_uses_credentials_as_given(self, monkeypatch):
        from application_sdk import _obstore_config
        from application_sdk.storage import cloud

        built: list[tuple[str, dict]] = []

        def _make(settings, **_kwargs):
            config, _opts = _obstore_config.s3_store_args(settings, {})
            built.append((settings.bucket, dict(config or {})))
            return MemoryStore()

        monkeypatch.setattr(_obstore_config, "build_s3_store", _make)
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT", raising=False)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", _async_return("us-west-2"))
        credentials = {
            "authType": "s3",
            "username": "access-a",
            "password": "secret-a",
            "extra": {"s3_bucket": "b"},
        }
        store = CloudStore.from_credentials(credentials)
        credentials["username"] = "access-b"
        credentials["extra"]["s3_bucket"] = "other"
        await store.list("x")
        bucket, config = built[-1]
        assert bucket == "b"
        assert config["aws_access_key_id"] == "access-a"
        assert config["aws_region"] == "us-west-2"

    async def test_download_checks_arguments_before_lookup(self, monkeypatch):
        from application_sdk.storage import cloud

        self._regions_built(monkeypatch)
        lookup = MagicMock(side_effect=_async_return("us-west-2"))
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        with pytest.raises(StorageConfigError):
            await store.download(key="k", prefix="p")
        lookup.assert_not_called()
