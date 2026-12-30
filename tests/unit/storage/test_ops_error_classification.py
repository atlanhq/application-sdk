"""Unit tests for how storage ops classify transfer failures.

Covers not-found detection, local-directory collisions, transfer error
families, Azure container-not-found, upload relocation and blobstorage
gateway auth classification, and HEAD-miss confirmation against a listing.
"""

from __future__ import annotations

import hashlib
from unittest.mock import AsyncMock, patch

import obstore
import pytest

from application_sdk.storage import _ops_seam
from application_sdk.storage.batch import list_keys
from application_sdk.storage.factory import create_local_store, create_memory_store
from application_sdk.storage.ops import (
    _exists_confirmed,
    _get_bytes,
    _get_file_meta_confirmed,
    _put,
    delete,
    download_file,
    exists,
    get_file_meta,
    normalize_key,
    upload_file,
)

# ---------------------------------------------------------------------------
# Typed not-found detection (BLDX-1155 #5: typed obstore exceptions)
# ---------------------------------------------------------------------------


class TestIsNotFound:
    """The not-found helper must recognise both built-in and typed exceptions."""

    def test_recognises_filenotfounderror(self) -> None:
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(FileNotFoundError("/no/such")) is True

    def test_recognises_obstore_typed_notfounderror(self) -> None:
        """obstore.exceptions.NotFoundError must be classified as not-found."""
        from application_sdk.storage.ops import _is_not_found

        try:
            from obstore.exceptions import NotFoundError as ObstoreNotFoundError
        except ImportError:  # pragma: no cover — older obstore
            pytest.skip("obstore.exceptions.NotFoundError not available")

        assert _is_not_found(ObstoreNotFoundError("missing key")) is True

    def test_does_not_match_unrelated_messages(self) -> None:
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(RuntimeError("internal failure")) is False
        assert _is_not_found(PermissionError("denied")) is False

    def test_substring_fallback_still_works(self) -> None:
        """A generic error is identified by its 404 status, or by its words."""
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(RuntimeError("status code: 404 Not Found")) is True
        assert _is_not_found(RuntimeError("key not found in bucket")) is True

    @pytest.mark.parametrize(
        "message",
        [
            "Access is denied. (os error 5)",
            "Unable to open file /tmp/t: Access is denied. (os error 5)",
            "Is a directory (os error 21)",
            "403 Forbidden: caller lacks storage.objects.delete",
        ],
        ids=["denied", "denied-opening-a-directory", "is-a-directory", "http-403"],
    )
    def test_permission_and_io_wordings_are_never_not_found(self, message) -> None:
        """FND-341: this helper backs delete(), exists(), the chunked download and
        delete_prefix, so anything it calls not-found is downgraded fleet-wide —
        delete()/exists() return False, delete_prefix() takes its benign path.
        A permission or I/O failure must never reach those paths; it has to raise.

        The Windows directory-stat shape is listed deliberately: the narrow
        relaxation for it lives in :func:`_is_local_dir_collision` and is consulted
        at exactly one call site, never widened into this shared classifier.
        """
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(RuntimeError(message)) is False


class TestIsLocalDirCollision:
    """A local store key that resolves to a directory is 'no object', not a 403.

    FND-341: the relaxation exists so the root-marker probe does not read a
    directory stat as a permission failure. It must be decided by what the key
    resolves to — never by message wording alone, which would reclassify a
    genuine failure that happens to be worded the same way.
    """

    # The wording a Windows LocalStore produces when it stats a directory; used
    # to prove the *facts* outrank it in both directions.
    WINDOWS_DIR_STAT = (
        "Generic LocalFileSystem error: Unable to open file "
        "C:\\store\\t: Access is denied. (os error 5)"
    )

    def test_directory_key_is_a_collision(self, tmp_path) -> None:
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)
        (tmp_path / "t").mkdir()

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is True
        )

    def test_nested_directory_key_is_a_collision(self, tmp_path) -> None:
        """Keys are '/'-separated regardless of the host OS separator."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)
        (tmp_path / "a" / "b").mkdir(parents=True)

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "a/b")
            is True
        )

    def test_regular_file_is_not_a_collision(self, tmp_path) -> None:
        """A regular *file* at the key is not a directory collision, even
        though the error is worded exactly like the directory stat. ``is_dir``
        is ``False`` for a file, so the probe leaves the failure fatal — this
        pins the dangerous ``is_dir() == True`` regression direction."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)
        (tmp_path / "t").write_bytes(b"x")

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is False
        )

    def test_missing_key_is_not_a_collision(self, tmp_path) -> None:
        """Nothing at the key at all — `_is_not_found` owns that, not this."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is False
        )

    def test_non_local_store_is_never_a_collision(self) -> None:
        """Cloud backends have no directories, so a 403 worded like Windows'
        ERROR_ACCESS_DENIED must not be reclassified as a missing object."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_memory_store()

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is False
        )

    @pytest.mark.parametrize(
        "message,expected",
        [
            (WINDOWS_DIR_STAT, True),
            (
                "Generic LocalFileSystem error: Unable to open file "
                "/store/t: Is a directory (os error 21)",
                True,
            ),
            ("Access is denied. (os error 5)", False),
            ("403 Forbidden: caller lacks storage.objects.get", False),
            (
                "Unable to open file /store/a.txt: Too many open files (os error 24)",
                False,
            ),
            ("internal failure", False),
        ],
        ids=[
            "windows-dir-stat",
            "posix-is-a-directory",
            "bare-denied",
            "http-403",
            "unrelated-open-failure",
            "unrelated",
        ],
    )
    def test_rootless_store_falls_back_to_the_conjunctive_message_shape(
        self, message, expected
    ) -> None:
        """A LocalStore with no prefix cannot resolve a key to a path here, so
        the message shape is all there is — and it stays conjunctive."""
        from obstore.store import LocalStore

        from application_sdk.storage.ops import _is_local_dir_collision

        store = LocalStore()
        assert store.prefix is None  # premise of the fallback branch

        assert _is_local_dir_collision(RuntimeError(message), store, "t") is expected


class TestClassifyTransferError:
    """Failure classification drives the error_family metric label (BLDX-1513)."""

    @pytest.mark.parametrize(
        "error_class, family",
        [
            (None, "none"),
            ("TimeoutError", "timeout"),
            ("BodyTimedOut", "timeout"),
            ("NotFoundError", "not_found"),
            ("GenericError", "generic"),
            ("PermissionError", "other"),
        ],
    )
    def test_families(self, error_class, family) -> None:
        from application_sdk.storage._telemetry import _classify_transfer_error

        assert _classify_transfer_error(error_class) == family


# Azure container-not-found detection
# ---------------------------------------------------------------------------


class TestIsAzureContainerNotFound:
    """_is_azure_container_not_found must recognise container-absent errors."""

    def test_container_not_found_code(self) -> None:
        from application_sdk.storage._ops_errors import _is_azure_container_not_found

        assert (
            _is_azure_container_not_found(
                RuntimeError(
                    "AzureError: ContainerNotFound — "
                    "The specified container does not exist."
                )
            )
            is True
        )

    def test_prose_message(self) -> None:
        from application_sdk.storage._ops_errors import _is_azure_container_not_found

        assert (
            _is_azure_container_not_found(
                RuntimeError("The specified container does not exist.")
            )
            is True
        )

    def test_unrelated_error_returns_false(self) -> None:
        from application_sdk.storage._ops_errors import _is_azure_container_not_found

        assert _is_azure_container_not_found(RuntimeError("BlobNotFound")) is False
        assert _is_azure_container_not_found(RuntimeError("permission denied")) is False
        assert _is_azure_container_not_found(FileNotFoundError("key")) is False

    async def test_put_raises_storage_config_error_on_container_not_found(
        self, tmp_path
    ) -> None:
        """_put must re-raise as StorageConfigError for Azure container-absent."""
        from application_sdk.storage.errors import StorageConfigError
        from application_sdk.storage.factory import create_memory_store

        azure_err = RuntimeError(
            "AzureError: ContainerNotFound — The specified container does not exist."
        )
        store = create_memory_store()
        with patch("obstore.put_async", AsyncMock(side_effect=azure_err)):
            with pytest.raises(StorageConfigError, match="pre-create the container"):
                await _put("key/data.json", b"{}", store=store)

    async def test_upload_file_raises_storage_config_error_on_container_not_found(
        self, tmp_path
    ) -> None:
        """upload_file must re-raise as StorageConfigError for Azure container-absent."""
        from application_sdk.storage.errors import StorageConfigError
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import upload_file

        src = tmp_path / "data.json"
        src.write_bytes(b"{}")
        azure_err = RuntimeError(
            "AzureError: ContainerNotFound — The specified container does not exist."
        )
        store = create_memory_store()
        with (
            patch(
                "application_sdk.storage.ops.obstore.open_writer_async",
                side_effect=azure_err,
            ),
            pytest.raises(StorageConfigError, match="pre-create the container"),
        ):
            await upload_file("key/data.json", src, store=store)


class TestUploadFileRelocationClassification:
    """A mid-run bucket relocation must surface typed, not as a generic StorageError.

    Defence in depth for the preflight storage probe: a relocation that starts
    *after* the gate passed still hits the upload path, and the failure must
    carry the platform-attributed relocation code and remediation hint instead
    of the generic DEPENDENCY_UNAVAILABLE_STORAGE.
    """

    _RELOCATION_MESSAGE = (
        "Generic GCS error: Server returned non-2xx status code: 400 Bad "
        "Request: <Error><Code>PreconditionFailed</Code><Message>Invalid "
        "precondition during a custom dual-region, or multi-region bucket "
        "relocation.</Message></Error>"
    )

    async def test_relocation_raises_typed_error(self, store, tmp_path) -> None:
        from unittest import mock

        from application_sdk.storage.errors import StorageBucketRelocationError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(self._RELOCATION_MESSAGE),
        ):
            with pytest.raises(StorageBucketRelocationError) as excinfo:
                await upload_file("test/column.json", f, store)
        err = excinfo.value
        assert err.code == "DEPENDENCY_UNAVAILABLE_STORAGE_RELOCATION"
        assert err.suggested_action and "relocation" in err.suggested_action
        assert err.key == "test/column.json"
        # The human-readable log line must carry the dedicated AAF code too —
        # dashboards keyed on AAF-STR-* must be able to tell a relocation from
        # the generic AAF-STR-004 the original incident was chased under.
        assert "[AAF-STR-008]" in str(err)

    async def test_ordinary_failure_still_generic(self, store, tmp_path) -> None:
        from unittest import mock

        from application_sdk.storage.errors import StorageError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception("connection reset by peer"),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert excinfo.value.code == "DEPENDENCY_UNAVAILABLE_STORAGE"


class TestUploadFileGatewayAuthClassification:
    """A blobstorage-gateway 401 must not read as a rejected credential.

    Atlan's ``/api/blobstorage`` proxy verifies SigV4 by looking the signing
    key's secret up in Keycloak per request, and maps every failure of that
    lookup — its own 30s timeout included — onto
    ``401 {"code": 1005, "error": "Invalid Client"}``. The credential is a
    static Keycloak client id/secret the SDR preflight already exercised at
    startup, so a 1005 mid-run is the gateway being unavailable. Surfacing it
    as "lacked valid authentication credentials" sends an operator to rotate
    working credentials. (FND-2076)
    """

    # Verbatim from a prior production failure, minus the tenant host. The
    # 30.19s is the plugin's own ``context.WithTimeout(30*time.Second)`` on the
    # Keycloak call expiring — the tell that separates this from a genuinely
    # bad key.
    _GATEWAY_401 = (
        "Error performing PUT https://tenant.example.com/api/blobstorage/"
        "atlan-bucket/artifacts/apps/example/workflows/run-extract/raw/"
        "folders/0.json in 30.191040891s - Server returned non-2xx status "
        'code: 401 Unauthorized: {"code":1005,"error":"Invalid Client",'
        '"message":"Client authentication failed"}'
    )

    async def test_gateway_401_raises_typed_error(self, store, tmp_path) -> None:
        from unittest import mock

        from application_sdk.storage.errors import StorageGatewayAuthUnavailableError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(self._GATEWAY_401),
        ):
            with pytest.raises(StorageGatewayAuthUnavailableError) as excinfo:
                await upload_file("test/column.json", f, store)
        err = excinfo.value
        assert err.code == "DEPENDENCY_UNAVAILABLE_STORAGE_GATEWAY_AUTH"
        assert "[AAF-STR-010]" in str(err)
        assert err.http_status == 401
        assert err.provider_code == "1005"
        # The remediation is the whole point of the leaf: an operator must be
        # told *not* to touch credentials that are working.
        assert err.suggested_action and "Do not rotate" in err.suggested_action

    async def test_gateway_401_is_still_retryable(self, store, tmp_path) -> None:
        """Classification must not turn a transient into a terminal failure."""
        from unittest import mock

        from application_sdk.storage.errors import StorageError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(self._GATEWAY_401),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert excinfo.value.effective_retryable is True

    async def test_ordinary_401_stays_generic(self, store, tmp_path) -> None:
        """Only the gateway's own code routes here — a bare 401 must not.

        The store-side 401s this leaf must never swallow are the ones where the
        credential really is wrong. They carry no ``1005``, so they fall
        through to the generic StorageError exactly as before.
        """
        from unittest import mock

        from application_sdk.storage.errors import (
            StorageError,
            StorageGatewayAuthUnavailableError,
        )

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(
                "Error performing PUT https://s3.example.com/b/k in 0.2s - "
                "Server returned non-2xx status code: 401 Unauthorized: "
                "<Error><Code>InvalidAccessKeyId</Code></Error>"
            ),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert not isinstance(excinfo.value, StorageGatewayAuthUnavailableError)
        assert excinfo.value.code == "DEPENDENCY_UNAVAILABLE_STORAGE"

    async def test_gateway_code_on_a_non_401_stays_generic(
        self, store, tmp_path
    ) -> None:
        """Both halves of the pair are load-bearing, not just the code."""
        from unittest import mock

        from application_sdk.storage.errors import (
            StorageError,
            StorageGatewayAuthUnavailableError,
        )

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(
                "Error performing PUT https://tenant.example.com/api/"
                "blobstorage/b/k in 0.2s - Server returned non-2xx status "
                'code: 500 Internal Server Error: {"code":1005}'
            ),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert not isinstance(excinfo.value, StorageGatewayAuthUnavailableError)

    @pytest.mark.parametrize(
        ("op", "obstore_fn", "call"),
        [
            ("exists", "head_async", lambda s: exists("test/k.json", s)),
            ("get_file_meta", "head_async", lambda s: get_file_meta("test/k.json", s)),
            ("_get_bytes", "get_async", lambda s: _get_bytes("test/k.json", s)),
            ("delete", "delete_async", lambda s: delete("test/k.json", s)),
            (
                "download_file",
                "get_async",
                lambda s: download_file("test/k.json", "/tmp/unused-k.json", s),
            ),
            ("list_keys", "list", lambda s: list_keys("test/", s)),
        ],
    )
    async def test_every_read_path_classifies_the_gateway_401(
        self, store, op, obstore_fn, call
    ) -> None:
        """Not just the write paths.

        `verify_refs` HEADs through `exists()`, and the third and final attempt
        of the run that motivated this leaf died on exactly that HEAD. A leaf
        wired only into `upload_file`/`put` would have let the op the run
        actually failed on keep reporting a rejected credential. Each of these
        previously raised a bare `StorageError` built in place, bypassing
        `_storage_error_for` entirely — and with it the http_status /
        provider_code / target evidence every other failure carries.
        """
        from unittest import mock

        from application_sdk.storage.errors import StorageGatewayAuthUnavailableError

        # One patch covers `batch` too: both modules reference the same
        # `obstore` module object, so patching the attribute there patches it
        # for every importer.
        with mock.patch(
            f"application_sdk.storage.ops.obstore.{obstore_fn}",
            side_effect=Exception(self._GATEWAY_401),
        ):
            with pytest.raises(StorageGatewayAuthUnavailableError) as excinfo:
                await call(store)
        assert excinfo.value.http_status == 401
        assert excinfo.value.provider_code == "1005"
        assert excinfo.value.suggested_action

    @pytest.mark.parametrize(
        ("obstore_fn", "call", "expected"),
        [
            ("head_async", lambda s: exists("test/k.json", s), False),
            ("head_async", lambda s: get_file_meta("test/k.json", s), None),
            ("get_async", lambda s: _get_bytes("test/k.json", s), None),
            ("delete_async", lambda s: delete("test/k.json", s), False),
        ],
    )
    async def test_not_found_contracts_are_unchanged(
        self, store, obstore_fn, call, expected
    ) -> None:
        """Routing through the classifier must not swallow the None/False API.

        These four document "missing key" as a return value, not an exception.
        The classifier sits *after* that short-circuit, so it must stay
        unreachable for a 404.
        """
        from unittest import mock

        with mock.patch(
            f"application_sdk.storage.ops.obstore.{obstore_fn}",
            side_effect=FileNotFoundError("Object at location test/k.json not found"),
        ):
            assert await call(store) is expected


# ---------------------------------------------------------------------------
# HEAD-miss confirmation (FND-4896)
# ---------------------------------------------------------------------------

_GATEWAY_LIST_404 = (
    "Server returned non-2xx status code: 404 Not Found: "
    '{"message":"no Route matched with those values"}'
)


def _bodiless_head_404(missed: set[str] | None = None):
    """Make HEAD answer a bodiless 404 — the shape a gateway without routes
    gives — for *missed* keys (every key when ``None``), and hit the store
    for the rest."""
    real_head = obstore.head_async

    async def head(st, key):
        if missed is None or key in missed:
            raise FileNotFoundError(f"Object at location {key} not found")
        return await real_head(st, key)

    return patch("application_sdk.storage.ops.obstore.head_async", side_effect=head)


class TestConfirmedHeadMiss:
    async def test_bodiless_head_miss_on_a_present_object_is_overruled_by_listing(
        self, store
    ) -> None:
        await _put("a/b/data.json", b"0123456789", store, normalize=False)

        with _bodiless_head_404():
            # The plain lookups report the existing object absent ...
            assert await get_file_meta("a/b/data.json", store, normalize=False) is None
            assert await exists("a/b/data.json", store, normalize=False) is False
            # ... the confirmed ones do not, and carry the listed size.
            meta = await _get_file_meta_confirmed(
                "a/b/data.json", store, normalize=False
            )
            assert await _exists_confirmed("a/b/data.json", store, normalize=False)

        assert meta is not None
        assert meta.size == 10

    async def test_real_miss_stays_a_miss(self, store) -> None:
        await _put("a/b/other.json", b"{}", store, normalize=False)
        await _put("a/b/data.json.sha256", b"{}", store, normalize=False)

        # A sibling, and the key's own sidecar, cannot stand in for the key.
        assert (
            await _get_file_meta_confirmed("a/b/data.json", store, normalize=False)
            is None
        )
        assert not await _exists_confirmed("a/b/data.json", store, normalize=False)

    async def test_zero_byte_key_with_children_is_not_filtered_as_a_marker(
        self, store
    ) -> None:
        """A real zero-byte ``dir`` beside ``dir/child`` looks like a folder
        marker; the marker filter HEADs it (and the gateway 404s that too), so
        the confirming listing must not filter it out."""
        await _put("a/dir", b"", store, normalize=False)
        await _put("a/dir/child.json", b"{}", store, normalize=False)

        with _bodiless_head_404():
            meta = await _get_file_meta_confirmed("a/dir", store, normalize=False)

        assert meta is not None
        assert meta.size == 0

    async def test_root_level_key_is_confirmed_under_the_bucket_root(
        self, store
    ) -> None:
        await _put("leaf.json", b"{}", store, normalize=False)

        with _bodiless_head_404():
            assert await _exists_confirmed("leaf.json", store, normalize=False)

    async def test_normalize_applies_to_the_key_before_the_lookup(self, store) -> None:
        key = normalize_key("a/data.json")
        await _put(key, b"{}", store, normalize=False)

        with _bodiless_head_404():
            assert await _exists_confirmed("a/data.json", store)

    async def test_head_hit_does_not_list(self, store) -> None:
        await _put("a/data.json", b"{}", store, normalize=False)

        with patch(
            "application_sdk.storage.ops.obstore.list",
            side_effect=AssertionError("listed on a hit"),
        ):
            assert await _exists_confirmed("a/data.json", store, normalize=False)

    async def test_shared_listing_cache_lists_each_parent_once(self, store) -> None:
        keys = [f"a/b/chunk-{i}.json" for i in range(5)]
        for key in keys:
            await _put(key, b"{}", store, normalize=False)
        cache: dict[str, dict[str, tuple[int, str | None]]] = {}
        real_list = obstore.list

        with (
            _bodiless_head_404(),
            patch(
                "application_sdk.storage.ops.obstore.list", side_effect=real_list
            ) as listing,
        ):
            for key in keys:
                assert await _exists_confirmed(
                    key, store, normalize=False, listing_cache=cache
                )

        assert listing.call_count == 1
        assert set(cache) == {"a/b/"}

    async def test_failed_listing_raises_retryable_error_not_absent(
        self, store
    ) -> None:
        from application_sdk.storage.errors import StorageGatewayNoRouteError

        async def listing(_store, *, prefix):
            raise RuntimeError(_GATEWAY_LIST_404)
            yield []  # Make the stand-in an async listing stream.

        with (
            _bodiless_head_404(),
            patch("application_sdk.storage.ops.obstore.list", side_effect=listing),
            patch.object(_ops_seam, "_retry_sleep", AsyncMock()),
            pytest.raises(StorageGatewayNoRouteError) as exc,
        ):
            await _get_file_meta_confirmed("a/data.json", store, normalize=False)

        assert exc.value.effective_retryable is True

    async def test_upload_readback_survives_a_bodiless_head_miss(
        self, store, tmp_path
    ) -> None:
        """The upload landed; a gateway's bodiless HEAD 404 on the readback
        must not report it absent and fail the upload."""
        f = tmp_path / "x.json"
        f.write_bytes(b"0123456789")

        with _bodiless_head_404({"up/x.json"}):
            digest = await upload_file("up/x.json", f, store, normalize=False)

        assert digest == hashlib.sha256(b"0123456789").hexdigest()
