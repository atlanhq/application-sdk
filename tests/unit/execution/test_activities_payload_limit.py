"""The payload-limit preflight before persist (FND-5737).

temporalio refuses a task result over the server's payload limit only when the
activity completes. These tests pin that the activity wrapper refuses it
first, so persist never uploads FileReferences that no recorded result names.
"""

from __future__ import annotations

from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.app.registry import TaskRegistry
from application_sdk.app.task import task
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import FileReference

# These tests intentionally import private Temporal helpers because they verify
# the task-to-activity adapter used internally by the SDK.
from application_sdk.execution._temporal import activities as activities_module
from application_sdk.execution._temporal.activities import (
    TaskContext,
    create_activity_from_task,
)


# Module-level types so get_type_hints can resolve them
class _LimitIn(Input, allow_unbounded_fields=True):
    name: str = "x"


class _BlobOut(Output, allow_unbounded_fields=True):
    blob: str = ""
    ref: FileReference = FileReference()


class TestOverLimitResultUploadsNothing:
    """FND-5737: the payload-size check runs before persist, not after it.

    temporalio refuses a result over the server's payload limit only when the
    activity completes. A refused result is never recorded, so anything
    persist had already uploaded would stay in the store, named by no result.
    """

    @pytest.fixture(autouse=True)
    def _fresh_limit_cache(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(activities_module, "_payload_error_limits", {})

    async def _run(
        self,
        tmp_path,
        blob_size: int,
        client: object | None = None,
        auto_materialize: bool = True,
    ) -> tuple[object, list[str]]:
        """Run a task returning a ``blob_size``-char result holding one
        ephemeral RETAINED ref; return the raised error (or None) and the
        store's keys."""
        import obstore

        from application_sdk.contracts.types import StorageTier
        from application_sdk.storage.factory import create_memory_store

        local = tmp_path / "rows.json"
        local.write_bytes(b"rows")

        class _OversizeApp(App):
            @task(timeout_seconds=60)
            async def emit(self, input: _LimitIn) -> _BlobOut:
                return _BlobOut(
                    blob="x" * blob_size,
                    ref=FileReference(
                        local_path=str(local),
                        tier=StorageTier.RETAINED,
                        auto_materialize=auto_materialize,
                    ),
                )

            async def run(self, input: _LimitIn) -> _BlobOut:
                return await self.emit(input)

        tasks = TaskRegistry.get_instance().get_tasks_for_app("_oversize-app")
        activity_fn = create_activity_from_task(
            next(t for t in tasks if t.name == "emit")
        )
        ctx = TaskContext(
            app_name="_oversize-app",
            task_name="emit",
            run_id="run-1",
            workflow_id="wf-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        store = create_memory_store()
        infra = mock.MagicMock()
        infra.storage = store
        infra.storage_put_attributes = None
        infra.upstream_storage = None
        info = mock.MagicMock(
            workflow_id="wf-1", workflow_run_id="run-1", activity_type="emit"
        )
        client_patch = (
            mock.patch.object(
                activities_module.activity,
                "client",
                side_effect=RuntimeError("Not in activity context"),
            )
            if client is None
            else mock.patch.object(
                activities_module.activity, "client", return_value=client
            )
        )
        error: object = None
        with (
            mock.patch.object(activities_module.activity, "info", return_value=info),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            client_patch,
        ):
            try:
                await activity_fn(ctx, _LimitIn(name="x"))
            except Exception as exc:  # noqa: BLE001 — returned for the caller to assert on
                error = exc
        keys = [str(item["path"]) for batch in obstore.list(store) for item in batch]
        return error, keys

    @staticmethod
    def _client(
        limit: int, host: str = "frontend:7233", data_converter: object = None
    ) -> mock.MagicMock:
        from temporalio.api.namespace.v1 import NamespaceInfo
        from temporalio.api.workflowservice.v1 import DescribeNamespaceResponse

        from application_sdk.execution._temporal.converter import (
            create_data_converter,
        )

        client = mock.MagicMock()
        client.namespace = "ns"
        client.service_client.config.target_host = host
        client.data_converter = data_converter or create_data_converter()
        client.workflow_service.describe_namespace = mock.AsyncMock(
            return_value=DescribeNamespaceResponse(
                namespace_info=NamespaceInfo(
                    limits=NamespaceInfo.Limits(blob_size_limit_error=limit)
                )
            )
        )
        return client

    async def test_result_over_default_limit_leaves_store_empty(self, tmp_path) -> None:
        from application_sdk.execution.errors import ApplicationError

        error, keys = await self._run(tmp_path, blob_size=2 * 1024 * 1024 + 1)

        assert isinstance(error, ApplicationError)
        assert error.type == "PayloadsTooLarge"
        assert error.non_retryable
        assert keys == []

    async def test_server_reported_limit_is_used_and_cached(self, tmp_path) -> None:
        from application_sdk.execution.errors import ApplicationError

        client = self._client(limit=16 * 1024)

        error, keys = await self._run(tmp_path, blob_size=32 * 1024, client=client)
        assert isinstance(error, ApplicationError)
        assert error.type == "PayloadsTooLarge"
        assert keys == []

        # Under the reported limit: persist runs and uploads the ref.
        error, keys = await self._run(tmp_path, blob_size=1024, client=client)
        assert error is None
        assert keys

        client.workflow_service.describe_namespace.assert_awaited_once()

    async def test_margin_covers_the_paths_persist_adds(self, tmp_path) -> None:
        from application_sdk.execution.errors import ApplicationError

        # Fits before persist, but not with the room persist needs for the
        # ref's storage paths.
        error, keys = await self._run(
            tmp_path, blob_size=15 * 1024 + 512, client=self._client(16 * 1024)
        )

        assert isinstance(error, ApplicationError)
        assert error.type == "PayloadsTooLarge"
        assert keys == []

    async def test_unreported_limit_falls_back_to_server_default(
        self, tmp_path
    ) -> None:
        # An older server reports 0: the 2 MiB default applies, not "no limit".
        error, keys = await self._run(
            tmp_path, blob_size=32 * 1024, client=self._client(limit=0)
        )
        assert error is None
        assert keys

        error, keys = await self._run(
            tmp_path, blob_size=2 * 1024 * 1024 + 1, client=self._client(limit=0)
        )
        assert getattr(error, "type", None) == "PayloadsTooLarge"
        assert keys == []

    async def test_measures_with_the_workers_codec(self, tmp_path) -> None:
        """F-0850e0: the size is the one the worker sends, after its codec."""
        import dataclasses as _dc

        from temporalio.api.common.v1 import Payload
        from temporalio.converter import PayloadCodec

        from application_sdk.execution._temporal.converter import (
            create_data_converter,
        )

        class _Doubling(PayloadCodec):
            async def encode(self, payloads):  # type: ignore[override]
                return [
                    Payload(metadata=dict(p.metadata), data=p.data + p.data)
                    for p in payloads
                ]

            async def decode(self, payloads):  # type: ignore[override]
                return [
                    Payload(metadata=dict(p.metadata), data=p.data[: len(p.data) // 2])
                    for p in payloads
                ]

        converter = _dc.replace(create_data_converter(), payload_codec=_Doubling())
        # 10 KiB fits a 16 KiB limit unencoded, but not once the codec doubles it.
        error, keys = await self._run(
            tmp_path,
            blob_size=10 * 1024,
            client=self._client(16 * 1024, data_converter=converter),
        )
        assert getattr(error, "type", None) == "PayloadsTooLarge"
        assert keys == []

    async def test_external_storage_converter_is_not_checked(self, tmp_path) -> None:
        """Such a converter offloads a large payload rather than failing it."""
        import dataclasses as _dc

        from application_sdk.execution._temporal.converter import (
            create_data_converter,
        )

        converter = _dc.replace(create_data_converter())
        object.__setattr__(converter, "external_storage", mock.MagicMock())
        error, keys = await self._run(
            tmp_path,
            blob_size=32 * 1024,
            client=self._client(16 * 1024, data_converter=converter),
        )
        assert error is None
        assert keys

    async def test_opt_out_ref_adds_no_persist_margin(self, tmp_path) -> None:
        """F-54a847: persist skips an ``auto_materialize=False`` ref, so it
        gains no paths and takes no margin."""
        # The size that the margin tips over the limit for a persisted ref.
        error, keys = await self._run(
            tmp_path,
            blob_size=15 * 1024 + 512,
            client=self._client(16 * 1024),
            auto_materialize=False,
        )
        assert error is None
        assert keys == []  # persist left the opt-out ref alone

    async def test_limit_cached_per_endpoint_not_only_namespace(self) -> None:
        """F-24fe8e: two clusters sharing a namespace name keep their own limits."""
        low = self._client(16 * 1024, host="cluster-a:7233")
        high = self._client(64 * 1024, host="cluster-b:7233")

        assert await activities_module._payload_error_limit(low) == 16 * 1024
        assert await activities_module._payload_error_limit(high) == 64 * 1024
        assert await activities_module._payload_error_limit(low) == 16 * 1024
        low.workflow_service.describe_namespace.assert_awaited_once()
        high.workflow_service.describe_namespace.assert_awaited_once()

    async def test_concurrent_cold_lookups_share_one_rpc(self) -> None:
        """F-a65935: a burst on a cold cache sends one DescribeNamespace."""
        import asyncio

        client = self._client(16 * 1024)
        reply = client.workflow_service.describe_namespace.return_value
        release = asyncio.Event()

        async def _slow(*_args: object, **_kwargs: object) -> object:
            await release.wait()
            return reply

        client.workflow_service.describe_namespace.side_effect = _slow
        burst = [
            asyncio.ensure_future(activities_module._payload_error_limit(client))
            for _ in range(8)
        ]
        await asyncio.sleep(0)
        release.set()

        assert await asyncio.gather(*burst) == [16 * 1024] * 8
        client.workflow_service.describe_namespace.assert_awaited_once()

    async def test_failed_lookup_is_not_cached(self) -> None:
        client = self._client(16 * 1024)
        reply = client.workflow_service.describe_namespace.return_value
        client.workflow_service.describe_namespace.side_effect = [
            RuntimeError("frontend unavailable"),
            reply,
        ]

        default = activities_module._DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES
        assert await activities_module._payload_error_limit(client) == default
        assert await activities_module._payload_error_limit(client) == 16 * 1024
