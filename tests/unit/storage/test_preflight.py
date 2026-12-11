"""Unit tests for the SDR boot-time object-store access preflight.

Tests ``_probe_store``, and ``verify_object_store_access``
in isolation using synchronous fakes (the access classifier's own tests are in
``test_classify.py``) — no network, no obstore binary required.
The integration tests in ``tests/integration/storage/test_emulator_preflight.py``
cover the real obstore round-trip against MinIO.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk.storage.preflight import (
    ObjectStoreCheckResult,
    _probe_store,
    check_object_store_access,
    verify_object_store_access,
)

# ---------------------------------------------------------------------------
# _probe_store — fake store using AsyncMock
# ---------------------------------------------------------------------------


def _fake_store() -> Any:
    """Return a minimal fake store object (value unused by _probe_store directly)."""
    return MagicMock()


async def _run_probe(
    store: Any, put_side_effect=None, head_side_effect=None
) -> str | None:
    """Run ``_probe_store`` with obstore functions replaced by async fakes."""
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(side_effect=put_side_effect)
    fake_obstore.head_async = AsyncMock(side_effect=head_side_effect)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        return await _probe_store(store, "deployment", "objectstore")


async def test_probe_store_success() -> None:
    """Write and read both succeed → None returned."""
    result = await _run_probe(_fake_store())
    assert result is None


async def test_probe_store_write_fails_permission_denied() -> None:
    """Write raises 403 → failure message mentioning 'permission denied'."""
    result = await _run_probe(
        _fake_store(),
        put_side_effect=Exception("403 Forbidden"),
    )
    assert result is not None
    assert "write failed" in result
    assert "permission denied" in result
    assert "objectstore" in result


async def test_probe_store_write_fails_invalid_credentials() -> None:
    """Write raises 401 → failure message mentioning 'invalid credentials'."""
    result = await _run_probe(
        _fake_store(),
        put_side_effect=Exception("401 InvalidAccessKeyId"),
    )
    assert result is not None
    assert "invalid credentials" in result


async def test_probe_store_head_fails_after_write_succeeds() -> None:
    """Write succeeds, HEAD fails → read failure returned."""
    result = await _run_probe(
        _fake_store(),
        put_side_effect=None,
        head_side_effect=Exception("403 Forbidden"),
    )
    assert result is not None
    assert "read/head failed" in result
    assert "permission denied" in result


# ---------------------------------------------------------------------------
# verify_object_store_access — integration over the full function
# ---------------------------------------------------------------------------


def _make_infra(*, storage=None, upstream_storage=None):
    """Build a real InfrastructureContext holding the two store handles.

    The real dataclass, not a mock: ``single_store`` is a derived property and a
    ``MagicMock`` would answer it truthily whatever the handles are, quietly
    skipping the upstream probe.
    """
    from application_sdk.infrastructure.context import InfrastructureContext

    return InfrastructureContext(storage=storage, upstream_storage=upstream_storage)


async def test_verify_noop_when_sdr_disabled(monkeypatch) -> None:
    """ENABLE_ATLAN_UPLOAD=False → function returns immediately without probing."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", False)

    # storage=None would explode if any probe was attempted
    infra = _make_infra(storage=None, upstream_storage=None)
    await verify_object_store_access(infra)  # must not raise


async def test_verify_fails_when_upstream_absent_in_sdr(monkeypatch) -> None:
    """SDR mode + upstream_storage=None → ObjectStorePreflightError mentioning upstream.

    Defense-in-depth check: the primary guard is the binding factory raising
    ``StorageBindingNotFoundError`` at construction time (``required=True``);
    this catches any caller that bypasses the factory and passes
    ``upstream_storage=None`` directly.
    """
    import application_sdk.constants as constants_mod
    from application_sdk.storage.errors import ObjectStorePreflightError

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_store = _fake_store()
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()

    infra = _make_infra(storage=fake_store, upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        with pytest.raises(ObjectStorePreflightError) as exc_info:
            await verify_object_store_access(infra)

    err = exc_info.value
    assert err.failure_count >= 1
    msg = str(err)
    assert "upstream" in msg
    assert "ENABLE_ATLAN_UPLOAD" in msg


async def test_verify_probes_an_aliased_upstream_store_once(monkeypatch) -> None:
    """SDR mode + both store names on one component → one handle, one probe.

    Startup aliases ``upstream_storage`` to the deployment store on that
    wiring.  The absent-upstream hard-fail must not fire (a store *is*
    configured), and the same bucket must not be probed twice.
    """
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_store = _fake_store()
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()

    infra = _make_infra(storage=fake_store, upstream_storage=fake_store)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        await verify_object_store_access(infra)  # must not raise

    assert fake_obstore.put_async.await_count == 1


async def test_verify_fails_when_store_is_none_in_sdr(monkeypatch) -> None:
    """SDR mode + deployment store is None → ObjectStorePreflightError."""
    import application_sdk.constants as constants_mod
    from application_sdk.storage.errors import ObjectStorePreflightError

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    # Upstream present but deployment is None
    fake_store = _fake_store()
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()

    infra = _make_infra(storage=None, upstream_storage=fake_store)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        with pytest.raises(ObjectStorePreflightError) as exc_info:
            await verify_object_store_access(infra)

    err = exc_info.value
    assert err.failure_count >= 1
    assert "store is None" in str(err)


async def test_verify_passes_both_stores_healthy(monkeypatch) -> None:
    """SDR mode + both stores respond → no error raised."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_store = _fake_store()
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()

    infra = _make_infra(storage=fake_store, upstream_storage=fake_store)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        await verify_object_store_access(infra)  # must not raise


async def test_verify_timeout_classified_as_connectivity(monkeypatch) -> None:
    """A probe that times out is reported as 'connectivity / unknown'."""
    import application_sdk.constants as constants_mod
    from application_sdk.storage.errors import ObjectStorePreflightError

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    # Patch the probe to block indefinitely; asyncio.wait_for will fire TimeoutError
    async def _stall(*args, **kwargs):
        await asyncio.sleep(9999)

    fake_upstream = _fake_store()
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()

    infra = _make_infra(storage=_fake_store(), upstream_storage=fake_upstream)

    with (
        patch(
            "application_sdk.storage.preflight._probe_store_structured",
            side_effect=_stall,
        ),
        patch("application_sdk.storage.preflight._PROBE_TIMEOUT_SECS", 0.01),
        pytest.raises(ObjectStorePreflightError) as exc_info,
    ):
        await verify_object_store_access(infra)

    msg = str(exc_info.value).lower()
    assert "timed out" in msg or "connectivity" in msg


# ---------------------------------------------------------------------------
# verify_object_store_access — which category the aggregate error carries
# ---------------------------------------------------------------------------


async def _verify_with_put_error(monkeypatch, *errors: Exception | None):
    """Run the boot preflight with one put outcome per probed store.

    ``None`` passes that store's probe. Returns the raised error.
    """
    import application_sdk.constants as constants_mod
    from application_sdk.storage.errors import ObjectStorePreflightError

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(side_effect=list(errors))
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=_fake_store())

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        with pytest.raises(ObjectStorePreflightError) as exc_info:
            await verify_object_store_access(infra)
    return exc_info.value


async def test_verify_timeout_is_dependency_unavailable(monkeypatch) -> None:
    """A probe timeout needs no config change, so it stays a retryable outage."""
    import application_sdk.constants as constants_mod
    from application_sdk.errors.categories import FailureCategory
    from application_sdk.storage.errors import ObjectStorePreflightError

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    async def _stall(*args, **kwargs):
        await asyncio.sleep(9999)

    infra = _make_infra(storage=_fake_store(), upstream_storage=_fake_store())
    with (
        patch(
            "application_sdk.storage.preflight._probe_store_structured",
            side_effect=_stall,
        ),
        patch("application_sdk.storage.preflight._PROBE_TIMEOUT_SECS", 0.01),
        pytest.raises(ObjectStorePreflightError) as exc_info,
    ):
        await verify_object_store_access(infra)

    err = exc_info.value
    assert err.category is FailureCategory.DEPENDENCY_UNAVAILABLE
    assert err.code == "DEPENDENCY_UNAVAILABLE_STORAGE_PREFLIGHT"
    assert err.effective_retryable is True
    assert err.failure_count == 2


async def test_verify_connectivity_failure_is_dependency_unavailable(
    monkeypatch,
) -> None:
    """An unclassified network failure on every failed store is an outage."""
    from application_sdk.storage.errors import ObjectStorePreflightError

    err = await _verify_with_put_error(
        monkeypatch, Exception("connection reset by peer"), None
    )
    assert type(err) is ObjectStorePreflightError
    assert err.failure_count == 1


async def test_verify_relocation_is_dependency_unavailable(monkeypatch) -> None:
    """A bucket relocation clears on its own, so it is not a precondition."""
    from application_sdk.storage.errors import ObjectStorePreflightError

    err = await _verify_with_put_error(
        monkeypatch,
        Exception("PreconditionFailed: the bucket relocation is in progress"),
        None,
    )
    assert type(err) is ObjectStorePreflightError


@pytest.mark.parametrize(
    "message",
    ["403 Forbidden", "401 Unauthorized: InvalidAccessKeyId"],
    ids=["permission-denied", "invalid-credentials"],
)
async def test_verify_credential_failure_is_precondition(monkeypatch, message) -> None:
    """A denied or invalid credential clears only once the config changes."""
    from application_sdk.errors.categories import FailureCategory
    from application_sdk.storage.errors import ObjectStorePreflightConfigError

    err = await _verify_with_put_error(monkeypatch, Exception(message), None)
    assert type(err) is ObjectStorePreflightConfigError
    assert err.category is FailureCategory.PRECONDITION
    assert err.code == "PRECONDITION_STORAGE_PREFLIGHT"
    assert err.effective_retryable is False


async def test_verify_mixed_failures_are_precondition(monkeypatch) -> None:
    """One store needing a config change makes the whole report PRECONDITION."""
    from application_sdk.storage.errors import ObjectStorePreflightConfigError

    err = await _verify_with_put_error(
        monkeypatch, Exception("connection reset by peer"), Exception("403 Forbidden")
    )
    assert type(err) is ObjectStorePreflightConfigError
    assert err.failure_count == 2


async def test_verify_missing_upstream_is_precondition(monkeypatch) -> None:
    """A missing upstream binding is a config fact, whatever the probes say."""
    import application_sdk.constants as constants_mod
    from application_sdk.storage.errors import (
        ObjectStorePreflightConfigError,
        ObjectStorePreflightError,
    )

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(side_effect=Exception("connection reset"))
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        with pytest.raises(ObjectStorePreflightError) as exc_info:
            await verify_object_store_access(infra)
    assert type(exc_info.value) is ObjectStorePreflightConfigError


async def test_verify_probe_failure_propagates_to_preflight_error(monkeypatch) -> None:
    """A non-None failure string from _probe_store propagates into ObjectStorePreflightError."""
    import application_sdk.constants as constants_mod
    from application_sdk.constants import DEPLOYMENT_OBJECT_STORE_NAME
    from application_sdk.storage.errors import ObjectStorePreflightError

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_store = _fake_store()
    fake_obstore = MagicMock()
    # put_async raises 403 → _probe_store returns a non-None failure string
    fake_obstore.put_async = AsyncMock(side_effect=Exception("403 Forbidden"))
    fake_obstore.head_async = AsyncMock()

    infra = _make_infra(storage=fake_store, upstream_storage=fake_store)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        with pytest.raises(ObjectStorePreflightError) as exc_info:
            await verify_object_store_access(infra)

    msg = str(exc_info.value)
    assert "write failed" in msg
    assert "permission denied" in msg
    assert DEPLOYMENT_OBJECT_STORE_NAME in msg


# ---------------------------------------------------------------------------
# check_object_store_access — non-raising structured probe (interactive path)
# ---------------------------------------------------------------------------


async def test_check_returns_empty_when_sdr_disabled(monkeypatch) -> None:
    """ENABLE_ATLAN_UPLOAD=False → [] with no probing."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", False)

    infra = _make_infra(storage=_fake_store(), upstream_storage=_fake_store())
    assert await check_object_store_access(infra) == []


async def test_check_returns_empty_when_infra_none(monkeypatch) -> None:
    """infra=None → [] even in SDR mode."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)
    assert await check_object_store_access(None) == []


async def test_check_success_both_stores(monkeypatch) -> None:
    """Both stores healthy → one passed result each, no error fields."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=_fake_store())

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_object_store_access(infra)

    assert len(results) == 2
    labels = [r.label for r in results]
    assert labels == ["deployment", "upstream"]
    assert all(r.passed for r in results)
    assert all(r.error_class is None and r.cause is None for r in results)


async def test_check_deployment_only_when_no_upstream(monkeypatch) -> None:
    """Upstream absent → only the deployment store is probed (no hard-fail here)."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_object_store_access(infra)

    assert len(results) == 1
    assert results[0].label == "deployment"
    assert results[0].passed is True


async def test_check_write_failure_returns_failed_result(monkeypatch) -> None:
    """A write failure → failed result carrying class/cause/hint and a message."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(side_effect=Exception("403 Forbidden"))
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_object_store_access(infra)

    assert len(results) == 1
    result = results[0]
    assert result.passed is False
    assert result.error_class == "permission denied"
    assert result.cause is not None and "403" in result.cause
    assert result.hint
    assert "access check failed" in result.message


async def test_check_head_failure_returns_failed_result(monkeypatch) -> None:
    """Write succeeds, HEAD fails → failed result flagged read/head."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock(side_effect=Exception("401 Unauthorized"))
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_object_store_access(infra)

    assert results[0].passed is False
    assert results[0].failed_operation == "read/head"
    assert results[0].error_class == "invalid credentials"


async def test_check_store_none_returns_not_configured(monkeypatch) -> None:
    """A None deployment store → a failed 'not configured' result, no raise."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    infra = _make_infra(storage=None, upstream_storage=None)
    results = await check_object_store_access(infra)

    assert len(results) == 1
    assert results[0].passed is False
    assert results[0].error_class == "not configured"


async def test_check_timeout_returns_connectivity_failure(monkeypatch) -> None:
    """A probe that times out → a connectivity failure result, no raise."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    async def _stall(*args, **kwargs):
        await asyncio.sleep(9999)

    infra = _make_infra(storage=_fake_store(), upstream_storage=None)
    with (
        patch(
            "application_sdk.storage.preflight._probe_store_structured",
            side_effect=_stall,
        ),
        patch("application_sdk.storage.preflight._PROBE_TIMEOUT_SECS", 0.01),
    ):
        results = await check_object_store_access(infra)

    assert len(results) == 1
    assert results[0].passed is False
    assert results[0].error_class == "connectivity / unknown"
    assert "timed out" in (results[0].cause or "")


def test_object_store_check_result_message_passed() -> None:
    """A passed result renders a positive, single-line message."""
    result = ObjectStoreCheckResult(
        label="deployment", binding_name="objectstore", passed=True
    )
    assert "read/write access confirmed" in result.message


def test_boot_formatter_renders_structured_result() -> None:
    """The boot wrapper formats a structured result into the historical block."""
    import application_sdk.storage.preflight as preflight_mod

    result = ObjectStoreCheckResult(
        label="deployment",
        binding_name="objectstore",
        passed=False,
        error_class="permission denied",
        cause="403 Forbidden",
        hint="grant access",
        failed_operation="write",
    )
    formatted = preflight_mod._format_boot_failure(result)
    assert "write failed [permission denied]" in formatted
    assert "403 Forbidden" in formatted


# ---------------------------------------------------------------------------
# Relocation classification + multipart-forced probe
# ---------------------------------------------------------------------------

_RELOCATION_MESSAGE = (
    "Generic GCS error: Server returned non-2xx status code: 400 Bad Request: "
    "<Error><Code>PreconditionFailed</Code><Message>Invalid precondition during "
    "a custom dual-region, or multi-region bucket relocation.</Message></Error>"
)


async def _run_probe_structured(
    store: Any,
    *,
    include_multipart_probe: bool,
    put_side_effects=None,
    head_side_effect=None,
):
    """Run ``_probe_store_structured`` with obstore replaced by async fakes.

    ``put_side_effects`` is a list applied across successive ``put_async``
    calls (plain write first, multipart write second).
    """
    from application_sdk.storage.preflight import _probe_store_structured

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(side_effect=put_side_effects)
    fake_obstore.head_async = AsyncMock(side_effect=head_side_effect)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        result = await _probe_store_structured(
            store,
            "deployment",
            "objectstore",
            include_multipart_probe=include_multipart_probe,
        )
    return result, fake_obstore


async def test_probe_multipart_disabled_by_default_single_put() -> None:
    """Without the flag, exactly one plain put runs — boot path unchanged."""
    result, fake_obstore = await _run_probe_structured(
        _fake_store(), include_multipart_probe=False
    )
    assert result.passed is True
    assert fake_obstore.put_async.await_count == 1
    assert not any(
        c.kwargs.get("use_multipart") for c in fake_obstore.put_async.await_args_list
    )


async def test_probe_multipart_forced_second_write() -> None:
    """With the flag, a second put runs with use_multipart=True."""
    result, fake_obstore = await _run_probe_structured(
        _fake_store(), include_multipart_probe=True
    )
    assert result.passed is True
    assert fake_obstore.put_async.await_count == 2
    multipart_call = fake_obstore.put_async.await_args_list[1]
    assert multipart_call.kwargs.get("use_multipart") is True
    assert multipart_call.kwargs.get("chunk_size") == 5 * 1024 * 1024


async def test_probe_multipart_relocation_failure_classified() -> None:
    """Plain put passes, multipart initiate rejected → relocation bucket, write-multipart phase."""
    result, _ = await _run_probe_structured(
        _fake_store(),
        include_multipart_probe=True,
        put_side_effects=[None, Exception(_RELOCATION_MESSAGE)],
    )
    assert result.passed is False
    assert result.failed_operation == "write-multipart"
    assert result.error_class == "bucket relocation in progress"
    assert "relocation" in (result.hint or "")


async def test_interactive_check_includes_multipart_probe(monkeypatch) -> None:
    """check_object_store_access catches a store that only rejects multipart."""
    import application_sdk.constants as constants_mod

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", True)

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(
        side_effect=[None, Exception(_RELOCATION_MESSAGE)]
    )
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_object_store_access(infra)

    assert results[0].passed is False
    assert results[0].error_class == "bucket relocation in progress"


# ---------------------------------------------------------------------------
# check_run_storage_access — the run-path (gate) probe
# ---------------------------------------------------------------------------


async def test_run_check_probes_without_sdr_mode(monkeypatch) -> None:
    """Unlike the SDR checker, the run-path checker probes in-cluster too."""
    import application_sdk.constants as constants_mod
    from application_sdk.storage.preflight import check_run_storage_access

    monkeypatch.setattr(constants_mod, "ENABLE_ATLAN_UPLOAD", False)

    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_run_storage_access(infra)

    assert len(results) == 1
    assert results[0].label == "deployment"
    assert results[0].passed is True
    # The run-path probe must exercise the multipart API the uploads use.
    assert any(
        c.kwargs.get("use_multipart") for c in fake_obstore.put_async.await_args_list
    )


async def test_run_check_empty_only_without_infra_context() -> None:
    """No infrastructure context at all → [] (unit tests, direct calls)."""
    from application_sdk.storage.preflight import check_run_storage_access

    assert await check_run_storage_access(None) == []


async def test_run_check_relocation_failure(monkeypatch) -> None:
    """A relocating bucket fails the run-path check with the relocation bucket."""
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock(
        side_effect=[None, Exception(_RELOCATION_MESSAGE)]
    )
    fake_obstore.head_async = AsyncMock()
    infra = _make_infra(storage=_fake_store(), upstream_storage=None)

    from application_sdk.storage.preflight import check_run_storage_access

    with patch.dict("sys.modules", {"obstore": fake_obstore}):
        results = await check_run_storage_access(infra)

    assert results[0].passed is False
    assert results[0].error_class == "bucket relocation in progress"
    assert results[0].failed_operation == "write-multipart"


async def test_run_check_timeout_bounded_by_budget() -> None:
    """A stalled probe is cut at the caller's budget and reported as connectivity."""
    from application_sdk.storage.preflight import check_run_storage_access

    async def _stall(*args, **kwargs):
        await asyncio.sleep(9999)

    infra = _make_infra(storage=_fake_store(), upstream_storage=None)
    with (
        patch(
            "application_sdk.storage.preflight._probe_store_structured",
            side_effect=_stall,
        ),
        patch("application_sdk.storage.preflight._RUN_PROBE_FLOOR_SECONDS", 0.01),
    ):
        results = await check_run_storage_access(infra, timeout_seconds=0.05)

    assert results[0].passed is False
    assert results[0].error_class == "connectivity / unknown"
    assert "timed out" in (results[0].cause or "")


async def test_run_check_missing_deployment_store_is_a_failed_check() -> None:
    """A binding that failed to parse must fail the check, not vanish.

    Mirrors check_object_store_access: storage=None on a live infra context is
    a deployment config gap — the one case preflight should certainly catch —
    not an absence of stores to probe.
    """
    from application_sdk.storage.preflight import check_run_storage_access

    results = await check_run_storage_access(
        _make_infra(storage=None, upstream_storage=None)
    )
    assert len(results) == 1
    assert results[0].label == "deployment"
    assert results[0].passed is False
    assert results[0].error_class == "not configured"


async def test_probe_writes_with_binding_put_attributes() -> None:
    """The probe must exercise the same put-attribute path real uploads use.

    A binding declaring e.g. a Storage-Class writes every artifact with it; a
    probe writing without attributes certifies a different code path (and lands
    its object in the wrong storage class).
    """
    from application_sdk.storage.preflight import _probe_store_structured

    attrs = {"Storage-Class": "STANDARD_IA"}
    fake_obstore = MagicMock()
    fake_obstore.put_async = AsyncMock()
    fake_obstore.head_async = AsyncMock()
    with (
        patch.dict("sys.modules", {"obstore": fake_obstore}),
        patch(
            "application_sdk.storage.ops._resolve_put_attributes",
            return_value=attrs,
        ),
    ):
        result = await _probe_store_structured(
            _fake_store(), "deployment", "objectstore", include_multipart_probe=True
        )
    assert result.passed is True
    assert fake_obstore.put_async.await_count == 2
    for call in fake_obstore.put_async.await_args_list:
        assert call.kwargs.get("attributes") == attrs


def test_relocation_error_exported_from_package_root() -> None:
    """StorageBucketRelocationError is importable like its eight siblings.

    Asserts the symbol rather than suppressing an unused import: the package
    root must re-export the class, list it in ``__all__`` beside its siblings
    (what the capability manifest reads), and it must stay catchable as a
    ``StorageError`` so existing domain catch sites keep working.
    """
    import application_sdk.storage as storage_pkg
    from application_sdk.storage import StorageBucketRelocationError, StorageError

    assert issubclass(StorageBucketRelocationError, StorageError)
    assert "StorageBucketRelocationError" in storage_pkg.__all__


# ---------------------------------------------------------------------------
# Cause sanitisation
# ---------------------------------------------------------------------------

_SIGNED_URL_ERROR = (
    "Generic S3 error: error sending request for url "
    "(https://bucket.s3.amazonaws.com/artifacts/x?X-Amz-Signature=deadbeefcafe"
    "&X-Amz-Credential=AKIAEXAMPLE%2F20260831%2Fus-east-1%2Fs3%2Faws4_request)"
)


@pytest.mark.parametrize("failing_phase", ["write", "read/head", "write-multipart"])
async def test_probe_cause_is_sanitised(failing_phase: str) -> None:
    """No probe may put a raw object-store error into user-facing text.

    ``ObjectStoreCheckResult.cause`` flows into ``.message``, which the boot
    formatter and the gate's ``_storage_failure_details`` both render for a
    human. Object-store errors carry the request URL, and for a presigned
    request that URL carries the signature — so every phase must route its
    cause through ``sanitize_cause_repr``.
    """
    exc = Exception(_SIGNED_URL_ERROR)
    puts: list = [None, None]
    head = None
    if failing_phase == "write":
        puts = [exc]
    elif failing_phase == "read/head":
        head = exc
    else:
        puts = [None, exc]

    result, _ = await _run_probe_structured(
        _fake_store(),
        include_multipart_probe=True,
        put_side_effects=puts,
        head_side_effect=head,
    )
    assert result.passed is False
    assert result.failed_operation == failing_phase
    assert result.cause is not None
    assert "X-Amz-Signature=deadbeefcafe" not in result.cause
    assert "X-Amz-Signature=***" in result.cause
    # The rendered, user-facing string is the thing that actually leaks.
    assert "deadbeefcafe" not in result.message


# ---------------------------------------------------------------------------
# Traceback sanitisation on the probe log paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("failing_phase", ["write", "read/head", "write-multipart"])
async def test_probe_log_does_not_emit_an_unredacted_traceback(
    failing_phase: str,
) -> None:
    """No probe may hand the logger an exception it will render verbatim.

    ``exc_info=True`` reaches the adaptor's ``_format_exception_stacktrace``,
    which calls ``traceback.format_exception`` with no redaction, and
    ``_extract_exception_attributes``, whose ``exception.message`` is a bare
    ``str(exc_value)``. Sanitising only the log *message* therefore still ships
    the presigned signature in the OTel attributes. These paths log
    ``safe_traceback(exc)`` instead: frames kept, secrets stripped.
    """
    from application_sdk.storage import preflight as preflight_mod

    exc = Exception(_SIGNED_URL_ERROR)
    puts: list = [None, None]
    head = None
    if failing_phase == "write":
        puts = [exc]
    elif failing_phase == "read/head":
        head = exc
    else:
        puts = [None, exc]

    # The SDK logger is loguru-backed and does not propagate to stdlib, so
    # caplog cannot see it — substitute the module's logger instead.
    with patch.object(preflight_mod, "logger") as mock_logger:
        result, _ = await _run_probe_structured(
            _fake_store(),
            include_multipart_probe=True,
            put_side_effects=puts,
            head_side_effect=head,
        )

    assert result.passed is False
    warnings = mock_logger.warning.call_args_list
    assert warnings, "the failing probe must log"
    for call in warnings:
        assert "exc_info" not in call.kwargs, (
            "exc_info renders the cause verbatim into exception.stacktrace and "
            "exception.message, neither of which the adaptor redacts"
        )
    rendered = " ".join(str(a) for call in warnings for a in call.args)
    assert "deadbeefcafe" not in rendered
    assert "X-Amz-Signature=***" in rendered
    # The frames are still there — that is why safe_traceback beats dropping it.
    assert "Traceback" in rendered


# ---------------------------------------------------------------------------
# timeout_seconds is a ceiling, not a suggestion
# ---------------------------------------------------------------------------


async def test_run_check_below_floor_budget_skips_instead_of_overrunning() -> None:
    """A budget under the per-store floor must not be silently overridden.

    ``timeout_seconds`` is documented as an overall budget. Raising the
    per-store timeout to the floor would make the call outlast the budget it
    was given; probing inside the share would time out and report a healthy
    store as a connectivity failure. Neither is honest, so the probes are
    skipped and the empty result reads as "unverified".
    """
    from application_sdk.storage.preflight import (
        _RUN_PROBE_FLOOR_SECONDS,
        check_run_storage_access,
    )

    infra = _make_infra(storage=_fake_store(), upstream_storage=None)
    with patch(
        "application_sdk.storage.preflight._probe_store_structured"
    ) as mock_probe:
        results = await check_run_storage_access(
            infra, timeout_seconds=_RUN_PROBE_FLOOR_SECONDS / 5
        )

    assert results == []
    mock_probe.assert_not_called()


async def test_run_check_never_raises_per_store_above_its_share() -> None:
    """Each store's timeout stays within its share of the declared budget."""
    from application_sdk.storage.preflight import check_run_storage_access

    seen: list[float] = []

    async def _capture(stores, *, per_store_timeout):
        seen.append(per_store_timeout)
        return []

    infra = _make_infra(storage=_fake_store(), upstream_storage=_fake_store())
    with patch("application_sdk.storage.preflight._check_stores", side_effect=_capture):
        await check_run_storage_access(infra, timeout_seconds=40)

    assert seen == [20.0], seen


class TestProbeTimeoutEnv:
    """``ATLAN_SDR_PREFLIGHT_TIMEOUT_SECS`` through the shared reader (FND-5223)."""

    KEY = "ATLAN_SDR_PREFLIGHT_TIMEOUT_SECS"

    def test_unset_or_empty_is_the_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.storage.preflight import _load_probe_timeout

        monkeypatch.delenv(self.KEY, raising=False)
        assert _load_probe_timeout() == 30.0
        monkeypatch.setenv(self.KEY, "")
        assert _load_probe_timeout() == 30.0

    def test_valid_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from application_sdk.storage.preflight import _load_probe_timeout

        monkeypatch.setenv(self.KEY, "60")
        assert _load_probe_timeout() == 60.0

    @pytest.mark.parametrize("raw", ["inf", "nan", "0", "-5", "abc"])
    def test_unusable_value_is_the_default(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        """``inf`` was accepted and made the probe wait forever on a blackholed
        endpoint, which is the stall this timeout exists to prevent."""
        from application_sdk.storage import preflight

        monkeypatch.setenv(self.KEY, raw)
        with (
            patch.object(preflight.logger, "warning") as warning,
            patch("application_sdk.common._env.logger.warning") as env_warning,
        ):
            assert preflight._load_probe_timeout() == 30.0
        assert warning.called or env_warning.called
