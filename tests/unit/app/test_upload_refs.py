"""FND-1790: App.upload_refs delivers a declaration, never a directory scan.

The fan-in half of the handoff.  Connectors that cross the SDR store boundary
have been hand-rolling this loop, and the hand-rolled version that scans
``os.path.join(output_path, "transformed")`` is wrong on any fanned-out run:
that directory is written by the activities, so the calling pod sees only the
subset that ran locally — and on a fully distributed run, nothing at all.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.storage import (
    DeclaredFile,
    UploadOutput,
    UploadRefsInput,
)
from application_sdk.contracts.types import FileReference, StorageTier, StoreTarget
from application_sdk.storage import _app_tasks as base_module
from application_sdk.storage.errors import UnplaceableDeclaredFileError
from application_sdk.validation import AssetCreationRules

SOURCE = "artifacts/apps/a/workflows/wf-1/run-1/transformed"
DEST = "artifacts/apps/atlan/workflows/wf-1/run-1/transformed"


class _In(Input, allow_unbounded_fields=True):
    pass


class _Out(Output, allow_unbounded_fields=True):
    pass


class _UploadRefsApp(App):
    async def run(self, input: _In) -> _Out:
        return _Out()


def _ref(entity: str, *, prefix: str = SOURCE) -> FileReference:
    return FileReference(
        local_path=f"/tmp/transformed/{entity}/entities.json",
        storage_path=f"{prefix}/{entity}/entities.json",
        is_durable=True,
    )


class TestUploadRefs:
    @pytest.fixture(autouse=True)
    def _validation(self):
        # The pre-handoff validation hook is covered in
        # test_upload_asset_validation.py; here it is only observed, so the
        # delivery tests never spawn a scan child over paths that do not exist.
        with mock.patch.object(
            base_module,
            "_warn_on_invalid_transformed_assets",
            new_callable=mock.AsyncMock,
        ) as hook:
            self.validation_hook = hook
            yield

    def _app(self) -> App:
        from application_sdk.app.context import AppContext

        app = _UploadRefsApp()
        app._context = AppContext(
            app_name=app._app_name,
            app_version="1",
            run_id="run-1",
            _storage=object(),
            _upstream_storage=object(),
        )
        return app

    def _patch_upload(self, app: App) -> mock.AsyncMock:
        """Stand in for ``_upload_impl``, echoing the destination key back."""

        async def _impl(input, *, validate_assets=True):  # noqa: ANN001 — mirrors UploadInput at the seam
            return UploadOutput(
                ref=FileReference(
                    local_path=input.local_path or None,
                    storage_path=input.storage_path,
                    is_durable=True,
                ),
                synced=True,
                reason="uploaded",
            )

        patcher = mock.patch.object(
            app, "_upload_impl", side_effect=_impl, new_callable=mock.AsyncMock
        )
        return patcher

    async def test_each_ref_is_uploaded_by_reference_under_the_new_prefix(
        self,
    ) -> None:
        app = self._app()
        files = [DeclaredFile(ref=_ref(e)) for e in ("database", "table")]

        with (
            self._patch_upload(app) as upload,
            mock.patch.object(
                app, "_verify_refs_impl", new_callable=mock.AsyncMock
            ) as verify,
        ):
            out = await app.upload_refs(
                UploadRefsInput(files=files, source_prefix=SOURCE, prefix=DEST)
            )

        keys = [c.args[0].storage_path for c in upload.await_args_list]
        assert keys == [
            f"{DEST}/database/entities.json",
            f"{DEST}/table/entities.json",
        ]
        # Every call carries the ref, so the SDK can stream from the deployment
        # store for files this pod never held.
        assert all(c.args[0].ref is not None for c in upload.await_args_list)
        assert out.prefix == DEST
        assert out.file_count == 2
        verify.assert_awaited_once()

    async def test_the_declaration_is_validated_once_as_one_batch(self) -> None:
        """FND-3414: a per-file orphan pass flags every cross-file parent."""
        app = self._app()
        files = [DeclaredFile(ref=_ref(e)) for e in ("database", "table", "column")]

        with (
            self._patch_upload(app) as upload,
            mock.patch.object(app, "_verify_refs_impl", new_callable=mock.AsyncMock),
        ):
            await app.upload_refs(
                UploadRefsInput(files=files, source_prefix=SOURCE, prefix=DEST)
            )

        # None of these refs is on this pod (their local paths do not exist), so
        # each is handed over by store key for the incomplete-batch warning.
        self.validation_hook.assert_awaited_once_with(
            [],
            app._app_name,
            not_local=[f.ref.storage_path for f in files],
            creation_rules=frozenset(),
        )
        # ...and never again per file inside the upload.
        assert all(
            c.kwargs == {"validate_assets": False} for c in upload.await_args_list
        )

    async def test_local_and_remote_parts_are_split_for_validation(
        self, tmp_path: Path
    ) -> None:
        app = self._app()
        local = tmp_path / "transformed" / "table" / "entities.json"
        local.parent.mkdir(parents=True)
        local.write_text("{}\n")
        files = [
            DeclaredFile(
                ref=FileReference(
                    local_path=str(local),
                    storage_path=f"{SOURCE}/table/entities.json",
                    is_durable=True,
                )
            ),
            DeclaredFile(ref=_ref("column")),  # written on another pod
        ]

        with (
            self._patch_upload(app),
            mock.patch.object(app, "_verify_refs_impl", new_callable=mock.AsyncMock),
        ):
            await app.upload_refs(
                UploadRefsInput(files=files, source_prefix=SOURCE, prefix=DEST)
            )

        self.validation_hook.assert_awaited_once_with(
            [str(local)],
            app._app_name,
            not_local=[f"{SOURCE}/column/entities.json"],
            creation_rules=frozenset(),
        )

    async def test_the_apps_creation_rules_reach_the_validation(self) -> None:
        rules = frozenset({AssetCreationRules.SQL_PARENTS})
        app = self._app()
        type(app).asset_validation_rules = rules
        try:
            with (
                self._patch_upload(app),
                mock.patch.object(
                    app, "_verify_refs_impl", new_callable=mock.AsyncMock
                ),
            ):
                await app.upload_refs(
                    UploadRefsInput(
                        files=[DeclaredFile(ref=_ref("table"))],
                        source_prefix=SOURCE,
                        prefix=DEST,
                    )
                )
        finally:
            del type(app).asset_validation_rules
        assert self.validation_hook.await_args.kwargs["creation_rules"] == rules

    async def test_a_single_upload_passes_the_apps_creation_rules(self) -> None:
        from application_sdk.contracts.storage import UploadInput

        class _Stop(Exception):
            pass

        rules = frozenset({AssetCreationRules.SQL_PARENTS})
        app = self._app()
        type(app).asset_validation_rules = rules
        # The hook runs before any transfer; stop there so no store is touched.
        self.validation_hook.side_effect = _Stop
        try:
            with pytest.raises(_Stop):
                await app._upload_impl(UploadInput(local_path="/tmp/transformed"))
        finally:
            del type(app).asset_validation_rules
        self.validation_hook.assert_awaited_once_with(
            "/tmp/transformed", app._app_name, creation_rules=rules
        )

    async def test_a_label_names_the_leaf(self) -> None:
        """The metabase shape: refs whose own keys carry no entity structure."""
        app = self._app()
        files = [
            DeclaredFile(ref=FileReference(storage_path="file_refs/abc.json"), label=t)
            for t in ("METABASECOLLECTION", "METABASEQUESTION")
        ]

        with (
            self._patch_upload(app) as upload,
            mock.patch.object(app, "_verify_refs_impl", new_callable=mock.AsyncMock),
        ):
            await app.upload_refs(UploadRefsInput(files=files, prefix=DEST))

        keys = [c.args[0].storage_path for c in upload.await_args_list]
        assert keys == [f"{DEST}/METABASECOLLECTION", f"{DEST}/METABASEQUESTION"]

    async def test_one_ref_keeps_the_same_shape_as_four(self) -> None:
        """A rule that recovers the entity segment from four refs and drops it
        from one delivers a differently-shaped tree on exactly the small runs
        nobody inspects. ``source_prefix`` is count-independent by design."""
        app = self._app()

        with (
            self._patch_upload(app) as upload,
            mock.patch.object(app, "_verify_refs_impl", new_callable=mock.AsyncMock),
        ):
            await app.upload_refs(
                UploadRefsInput(
                    files=[DeclaredFile(ref=_ref("database"))],
                    source_prefix=SOURCE,
                    prefix=DEST,
                )
            )

        assert upload.await_args.args[0].storage_path == (
            f"{DEST}/database/entities.json"
        )

    async def test_a_file_with_no_label_and_no_matching_source_prefix_raises(
        self,
    ) -> None:
        app = self._app()

        with (
            self._patch_upload(app),
            mock.patch.object(app, "_verify_refs_impl", new_callable=mock.AsyncMock),
            pytest.raises(UnplaceableDeclaredFileError) as exc,
        ):
            await app.upload_refs(
                UploadRefsInput(
                    files=[DeclaredFile(ref=_ref("database", prefix="somewhere/else"))],
                    source_prefix=SOURCE,
                    prefix=DEST,
                )
            )

        from application_sdk.errors.categories import Audience

        assert exc.value.audience is Audience.APP_OWNER

    async def test_every_upload_opts_in_to_raise_on_empty(self) -> None:
        """A declared file that contributes zero objects is a hole in the tree
        the consumer will walk, not a quiet day."""
        app = self._app()

        with (
            self._patch_upload(app) as upload,
            mock.patch.object(app, "_verify_refs_impl", new_callable=mock.AsyncMock),
        ):
            await app.upload_refs(
                UploadRefsInput(
                    files=[DeclaredFile(ref=_ref("database"))],
                    source_prefix=SOURCE,
                    prefix=DEST,
                )
            )

        assert upload.await_args.args[0].raise_on_empty is True
        assert upload.await_args.args[0].tier is StorageTier.RETAINED

    async def test_an_empty_declaration_returns_an_empty_prefix(self) -> None:
        """An empty tree is not a no-op to a consumer that diffs against it —
        it is "delete everything". The caller must hand on ``""``, not a prefix
        naming nothing."""
        app = self._app()

        with (
            self._patch_upload(app) as upload,
            mock.patch.object(
                app, "_verify_refs_impl", new_callable=mock.AsyncMock
            ) as verify,
        ):
            out = await app.upload_refs(UploadRefsInput(files=[], prefix=DEST))

        assert out.prefix == ""
        assert out.refs == []
        upload.assert_not_awaited()
        verify.assert_not_awaited()

    async def test_the_delivery_is_verified_in_the_store_it_landed_in(self) -> None:
        app = self._app()

        with (
            self._patch_upload(app),
            mock.patch.object(
                app, "_verify_refs_impl", new_callable=mock.AsyncMock
            ) as verify,
        ):
            await app.upload_refs(
                UploadRefsInput(
                    files=[DeclaredFile(ref=_ref("database"))],
                    source_prefix=SOURCE,
                    prefix=DEST,
                )
            )

        sent = verify.await_args.args[0]
        assert sent.store is StoreTarget.UPSTREAM
        assert sent.prefix == DEST
        assert sent.refs[0].storage_path == f"{DEST}/database/entities.json"
        # A HEAD, not a download of everything just delivered.
        assert sent.refs[0].auto_materialize is False

    async def test_verification_can_be_turned_off(self) -> None:
        app = self._app()

        with (
            self._patch_upload(app),
            mock.patch.object(
                app, "_verify_refs_impl", new_callable=mock.AsyncMock
            ) as verify,
        ):
            await app.upload_refs(
                UploadRefsInput(
                    files=[DeclaredFile(ref=_ref("database"))],
                    source_prefix=SOURCE,
                    prefix=DEST,
                    verify=False,
                )
            )

        verify.assert_not_awaited()


async def test_staging_path_prefixes_deliver_to_the_canonical_key(tmp_path) -> None:
    """A ``./local/tmp/...`` prefix names the same place as its store key, for
    ``upload_refs`` with its built-in check and for a direct ``verify_refs``."""
    from application_sdk.app.context import AppContext
    from application_sdk.constants import TEMPORARY_PATH
    from application_sdk.contracts.storage import VerifyRefsInput
    from application_sdk.storage.factory import create_memory_store
    from application_sdk.storage.ops import _get_bytes, upload_file

    deployment, upstream = create_memory_store(), create_memory_store()
    app = _UploadRefsApp()
    app._context = AppContext(
        app_name=app._app_name,
        app_version="1",
        run_id="run-1",
        _storage=deployment,
        _upstream_storage=upstream,
    )
    local = tmp_path / "entities.json"
    local.write_bytes(b"{}")
    key = f"{SOURCE}/table/entities.json"
    await upload_file(key, local_path=local, store=deployment, normalize=False)
    ref = FileReference(storage_path=key, is_durable=True)
    staging = TEMPORARY_PATH.rstrip("/")

    checked = await app.verify_refs(
        VerifyRefsInput(refs=[ref], prefix=f"{staging}/{SOURCE}")
    )
    out = await app.upload_refs(
        UploadRefsInput(
            files=[DeclaredFile(ref=ref)],
            source_prefix=f"{staging}/{SOURCE}",
            prefix=f"{staging}/{DEST}",
        )
    )

    assert checked.prefix == SOURCE
    assert out.prefix == DEST
    delivered = f"{DEST}/table/entities.json"
    assert await _get_bytes(delivered, upstream, normalize=False) == b"{}"


class TestUploadRefsFeedsTheStallWatchdog:
    """``upload_refs`` takes the ADR-0018 backstop (pinned in
    ``test_framework_task_timeouts.py``) and adds no progress hook of its own,
    because the transfer layer already emits one per file. Pin that premise."""

    def test_the_upload_path_it_delegates_to_marks_progress(self) -> None:
        """``upload_refs`` adds no hook of its own because the transfer layer
        already emits one per file. Pin that premise rather than the hook: if
        ``transfer.upload`` stopped marking, this task would go quiet and
        nothing here would notice.

        Since FND-3796 ``transfer.upload`` moves each local file through the
        persist engine's per-file step, ``reference._persist_file``, so that
        is where the mark lives now.
        """
        import inspect

        from application_sdk.storage import reference

        assert 'mark_progress("storage.upload_file")' in inspect.getsource(
            reference._persist_file
        )


class TestDeliveredDirectoryRefsStayVerifiable:
    """``upload_refs`` verifies its own delivery, and that check tells a
    directory from a file partly by the trailing slash on the key.

    A one-file directory has ``file_count == 1``, so the slash is the *only*
    signal left for it — and it comes from the transfer layer, not from here.
    If ``_make_upload_output`` stopped appending it, ``upload_refs`` would HEAD
    a one-file directory as an object key and fail a delivery that landed
    perfectly. Pin the premise where it actually lives.
    """

    def test_the_transfer_layer_marks_directory_refs_with_a_trailing_slash(
        self,
    ) -> None:
        from application_sdk.storage.transfer import _make_upload_output

        out = _make_upload_output(
            "/tmp/transformed/table",
            f"{DEST}/table",
            1,
            StorageTier.RETAINED,
            1,
            "uploaded",
            is_dir=True,
        )

        assert out.ref.storage_path == f"{DEST}/table/"
        assert out.ref.file_count == 1
