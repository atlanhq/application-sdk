"""SDR (Self Deployed Runtime) Temporal workflows for handler operations.

Exposes the three handler operations -- ``test_auth``, ``preflight_check``,
``fetch_metadata`` -- as durable, retryable Temporal workflows in addition to
the HTTP endpoints already served by :mod:`application_sdk.handler.service`.

The workflows are generic and registered once per worker.  At worker
assembly time, :func:`build_sdr_activities` binds the concrete Handler
instance into three activity closures; the workflows reference those
activities by name.

SDR is enabled by default and silently skipped when the worker is started
without a Handler (see ``create_worker(handler=...)``).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from application_sdk.common._env import env_int
    from application_sdk.credentials.agent import (
        SecretStoreCheckResult,
        check_secret_store_access,
        resolve_agent_credential,
    )
    from application_sdk.credentials.envelope import open_agent_spec
    from application_sdk.credentials.ref import CredentialRef
    from application_sdk.credentials.resolver import CredentialResolver
    from application_sdk.credentials.secret_mode import (
        SecretMode,
        current_secret_mode,
    )
    from application_sdk.credentials.spec import AgentCredentialSpec
    from application_sdk.errors.base import AppError
    from application_sdk.errors.leaves import (
        AppPermissionDeniedError,
        AppTimeoutError,
        AuthError,
        DependencyUnavailableError,
        PreconditionError,
        SourceUnavailableError,
    )
    from application_sdk.execution._temporal._failure_wire import (
        _translate_activity_failures,
    )
    from application_sdk.execution._temporal.preflight_persist import (
        worker_app_identity,
    )
    from application_sdk.handler._dispatch import (
        mirror_template_key,
        resolve_handler_op,
    )
    from application_sdk.handler._preflight_outcome import (
        PreflightSurface,
        emit_preflight_check_outcome,
        emit_preflight_crash_outcome,
    )
    from application_sdk.handler._warmup import _abandon
    from application_sdk.handler.context import bind_invocation_context
    from application_sdk.handler.contracts import (
        AuthInput,
        AuthOutput,
        HandlerCredential,
        MetadataInput,
        MetadataOutput,
        PreflightCheck,
        PreflightInput,
        PreflightOutput,
        PreflightStatus,
    )
    from application_sdk.infrastructure.context import get_infrastructure
    from application_sdk.observability.logger_adaptor import get_logger
    from application_sdk.preflight.platform import (
        StoragePlatformCheck,
        downgrade_on_storage_failure,
    )
    from application_sdk.preflight.runner import (
        CredentialsFailed,
        ResolvedCredentials,
        RunBudget,
        Verdict,
        check_budget_seconds,
        run_preflight,
    )
    from application_sdk.preflight.transport import InProcessPreflightTransport
    from application_sdk.storage.preflight import (
        ObjectStoreCheckResult,
        check_object_store_access,
    )

if TYPE_CHECKING:
    from application_sdk.handler.base import Handler

logger = get_logger(__name__)

# UI-facing check-row names for the object-store access probes appended to the
# SDR interactive preflight output.  "deployment" is the customer's own store;
# "upstream" is the Atlan upload proxy.
# Check *names* deliberately avoid the "SDR" acronym: the frontend title-cases
# the name by inserting a space before every capital, so "SDR" would render as
# "S D R". The SDR context lives in the (verbatim) messages below instead.
_OBJECT_STORE_CHECK_NAMES: dict[str, str] = {
    "deployment": "Deployment object store",
    "upstream": "Metadata upload connectivity",
}

# User-facing success copy per object-store role. Keeps the interactive
# preflight rows readable; the technical ObjectStoreCheckResult.message is still
# logged worker-side for the operator.
_OBJECT_STORE_SUCCESS_MESSAGES: dict[str, str] = {
    "deployment": (
        "Configured object store is accessible. Read and write access confirmed."
    ),
    "upstream": "SDR worker can upload metadata to Atlan.",
}

# Simple failure copy for the UI — states what failed, not how to fix it (the
# fix is the typed suggested action below). The technical probe error/hint stays
# in the worker log.
_OBJECT_STORE_FAILURE_MESSAGES: dict[str, str] = {
    "deployment": "Configured object store is not accessible.",
    "upstream": "SDR worker cannot upload metadata to Atlan.",
}

# Customer-facing remediation per (role, classifier bucket). The classifier's own
# hint (ObjectStoreCheckResult.hint) is engineer-facing and stays in the log;
# this is the user-facing next step keyed off the same error_class so the precise
# answer is no longer computed and discarded.
_OBJECT_STORE_ACTIONS: dict[tuple[str, str], str] = {
    (
        "deployment",
        "permission denied",
    ): "Grant the object store credentials read and write access to the bucket or container.",
    (
        "deployment",
        "invalid credentials",
    ): "Update the object store credentials — the key may be wrong, expired, or malformed.",
    (
        "deployment",
        "connectivity / unknown",
    ): "Check the object store endpoint, name, and network access from the SDR worker.",
    (
        "upstream",
        "permission denied",
    ): "Grant the upstream credentials read and write access to the Atlan upload target.",
    (
        "upstream",
        "invalid credentials",
    ): "Update the upstream credentials — the key may be wrong, expired, or malformed.",
    (
        "upstream",
        "connectivity / unknown",
    ): "Check that the SDR worker can reach Atlan, and verify the upstream endpoint.",
    (
        "deployment",
        "bucket relocation in progress",
    ): "The object store bucket is being relocated; uploads are rejected until the relocation completes. Retry afterwards — no credential change is needed.",
    (
        "upstream",
        "bucket relocation in progress",
    ): "The Atlan upload target is being relocated; uploads are rejected until the relocation completes. Retry afterwards — no credential change is needed.",
}


def _object_store_failure(
    *,
    label: str,
    error_class: str | None,
    binding_name: str,
    message: str,
    hint: str | None = None,
) -> AppError:
    """Map a failed object-store probe onto the taxonomy leaf for its bucket+role.

    A missing or unparseable binding (``"not configured"``) is a permanent
    deployment config gap, so it maps to ``PreconditionError`` (retryable=False)
    — never a transient outage the platform would retry. Its customer step is the
    probe's own ``hint`` ("add a Dapr component named ..."), which is otherwise
    engineer-facing and discarded.

    Permission and auth buckets use the USER leaves that already match
    (``AppPermissionDeniedError``, ``AuthError``) so a 403 is not retried as a
    transient outage. Remaining availability failures split on role: the
    customer-owned deployment store is ``SourceUnavailableError`` (USER); the
    upstream Atlan upload proxy is ``DependencyUnavailableError`` (PLATFORM).
    Customer-facing ``suggested_action`` is kept in every case.
    """
    bucket = error_class or "connectivity / unknown"
    action = _OBJECT_STORE_ACTIONS.get(
        (label, bucket),
        _OBJECT_STORE_ACTIONS.get((label, "connectivity / unknown")),
    )
    if bucket == "not configured":
        return PreconditionError(
            message=message,
            suggested_action=hint or action,
            resource=binding_name,
            expected_state="configured",
        )
    if bucket == "permission denied":
        return AppPermissionDeniedError(
            message=message,
            suggested_action=action,
            resource=binding_name,
            required_action="read and write",
        )
    if bucket == "invalid credentials":
        return AuthError(
            message=message,
            suggested_action=action,
            failure_reason=bucket,
        )
    if label == "upstream":
        return DependencyUnavailableError(
            message=message,
            suggested_action=action,
            service="object_store",
            target=binding_name,
            network_error=bucket,
        )
    return SourceUnavailableError(
        message=message,
        suggested_action=action,
        source_type=f"{label} object store",
        endpoint=binding_name,
        network_error=bucket,
    )


# Leading row asserting the SDR deployment itself is reachable: if this activity
# is executing, a worker on the customer's task queue picked it up. Name avoids
# the "SDR" acronym (frontend spaces out capitals → "S D R"); the message keeps it.
_SDR_REACHABLE_CHECK_NAME = "Deployment reachability"
_SDR_REACHABLE_MESSAGE = "The SDR worker is reachable."


SDR_TEST_AUTH_ACTIVITY = "sdr:test_auth"
SDR_PREFLIGHT_ACTIVITY = "sdr:preflight_check"
SDR_FETCH_METADATA_ACTIVITY = "sdr:fetch_metadata"


def _env_seconds(name: str, default: int) -> int:
    """Read a positive int number of seconds from ``name``, falling back on default.

    Mirrors the helper in LM's ``sdr_handler_proxy`` so the two sides tune from
    the same env-var convention. A missing, non-integer, or non-positive value
    falls back to ``default`` rather than raising — a ``0`` or negative timeout
    would otherwise flow into ``timedelta`` and be rejected by Temporal at
    activity-schedule time (a failure the inverted-pair warning below would not
    catch). Fallbacks on a *set* value are logged so the misconfig is visible.
    """
    return env_int(name, default, minimum=1)


# UI-facing wall-clock caps. schedule_to_close is the only timeout that ticks
# even when no worker is polling the queue — without it, a UI request to an
# offline SDR worker would hang forever. start_to_close still bounds in-flight
# execution once a worker picks the activity up.
#
# These defaults are deliberately generous: SDR handlers resolve credentials
# from a customer-side secret store (Dapr / K8s / cloud secret manager) which
# can be slow to respond, and the source check itself runs over the customer's
# network. Each cap is env-tunable (ATLAN_SDR_{AUTH,PREFLIGHT,METADATA}_{SCHEDULE,
# START}_TO_CLOSE_SECONDS — ATLAN_ prefixed per ADR-0009, matching the sibling
# ATLAN_SDR_PREFLIGHT_TIMEOUT_SECS) so a deployment fronting an especially slow
# store can raise them without an SDK release. Defaults are a flat 300s per
# activity (schedule_to_close == start_to_close): a single generous attempt,
# deliberately no in-schedule retry room. Invariant: start_to_close <=
# schedule_to_close in each pair; only a truly *inverted* override
# (start_to_close > schedule_to_close) is warned about at module load (below).
# Computed once at module load; the LM proxy's own WorkflowExecutionTimeout
# backstops sit just above these schedule_to_close values.
#
# NOTE: deliberately NO heartbeat_timeout. These activities run a single
# handler call (test_auth / preflight_check / fetch_metadata) and never call
# activity.heartbeat(), so setting a heartbeat_timeout would hard-cap runtime at
# that interval and fail any real source check that runs longer than it —
# start_to_close is the correct in-flight bound here.
def _load_timeout_pair(op: str, env_label: str) -> tuple[timedelta, timedelta]:
    """Read one activity's ``(start_to_close, schedule_to_close)`` from env.

    The default pairs are equal (flat 300s cap), but an operator can override
    either half independently. Warn (don't raise) only if the pair is truly
    *inverted* — start_to_close > schedule_to_close — which Temporal rejects at
    schedule time; equal pairs are a valid flat cap and stay silent.
    """
    start = timedelta(
        seconds=_env_seconds(f"ATLAN_SDR_{env_label}_START_TO_CLOSE_SECONDS", 300)
    )
    schedule = timedelta(
        seconds=_env_seconds(f"ATLAN_SDR_{env_label}_SCHEDULE_TO_CLOSE_SECONDS", 300)
    )
    if start > schedule:
        logger.warning(
            "SDR %s: start_to_close (%.0fs) > schedule_to_close (%.0fs); Temporal "
            "rejects a start_to_close larger than schedule_to_close. Check the "
            "ATLAN_SDR_%s_{START,SCHEDULE}_TO_CLOSE_SECONDS overrides.",
            op,
            start.total_seconds(),
            schedule.total_seconds(),
            env_label,
        )
    return start, schedule


_AUTH_START_TO_CLOSE, _AUTH_SCHEDULE_TO_CLOSE = _load_timeout_pair("test_auth", "AUTH")
_PREFLIGHT_START_TO_CLOSE, _PREFLIGHT_SCHEDULE_TO_CLOSE = _load_timeout_pair(
    "preflight_check", "PREFLIGHT"
)
_METADATA_START_TO_CLOSE, _METADATA_SCHEDULE_TO_CLOSE = _load_timeout_pair(
    "fetch_metadata", "METADATA"
)

# test_auth: fail-fast. A wrong password is non-retryable (AuthError) and
# never retries; a retryable error (a transient network error, an agent_json
# key mismatch during a rotation) gets one quick extra attempt, because the
# user is waiting on the UI. Temporal counts the first attempt.
_AUTH_RETRY = RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=1))
# preflight / fetch_metadata: brief retries against flaky sources, but bounded
# by schedule_to_close above.
_DEFAULT_RETRY = RetryPolicy(maximum_attempts=2, backoff_coefficient=2)


@workflow.defn(name="sdr:test_auth")
class SdrTestAuthWorkflow:
    """Durable wrapper around ``Handler.test_auth``."""

    @workflow.run
    async def run(self, input: AuthInput) -> AuthOutput:
        # Returns the typed AuthOutput; heracles normalizes it into the frontend
        # envelope at the API boundary (it owns the FE contract).
        return await workflow.execute_activity(
            SDR_TEST_AUTH_ACTIVITY,
            input,
            result_type=AuthOutput,
            retry_policy=_AUTH_RETRY,
            schedule_to_close_timeout=_AUTH_SCHEDULE_TO_CLOSE,
            start_to_close_timeout=_AUTH_START_TO_CLOSE,
        )


@workflow.defn(name="sdr:preflight_check")
class SdrPreflightCheckWorkflow:
    """Durable wrapper around ``Handler.preflight_check``."""

    @workflow.run
    async def run(self, input: PreflightInput) -> PreflightOutput:
        # Returns the typed PreflightOutput; heracles normalizes it into the
        # SageV2 envelope at the API boundary (it owns the FE contract).
        return await workflow.execute_activity(
            SDR_PREFLIGHT_ACTIVITY,
            input,
            result_type=PreflightOutput,
            retry_policy=_DEFAULT_RETRY,
            schedule_to_close_timeout=_PREFLIGHT_SCHEDULE_TO_CLOSE,
            start_to_close_timeout=_PREFLIGHT_START_TO_CLOSE,
        )


@workflow.defn(name="sdr:fetch_metadata")
class SdrFetchMetadataWorkflow:
    """Durable wrapper around ``Handler.fetch_metadata``."""

    @workflow.run
    async def run(self, input: MetadataInput) -> MetadataOutput:
        # Returns the typed MetadataOutput; heracles unwraps its objects into the
        # filter-tree `results` shape at the API boundary (it owns the FE contract).
        return await workflow.execute_activity(
            SDR_FETCH_METADATA_ACTIVITY,
            input,
            result_type=MetadataOutput,
            retry_policy=_DEFAULT_RETRY,
            schedule_to_close_timeout=_METADATA_SCHEDULE_TO_CLOSE,
            start_to_close_timeout=_METADATA_START_TO_CLOSE,
        )


SDR_WORKFLOWS: tuple[type, ...] = (
    SdrTestAuthWorkflow,
    SdrPreflightCheckWorkflow,
    SdrFetchMetadataWorkflow,
)


#: Seconds of the preflight activity's start-to-close kept back from the run's
#: budget, so the runner reports an overrun as TIMEOUT, and the crash row and
#: outcome are written, before Temporal ends the attempt.
_SDR_BUDGET_MARGIN_SECONDS = 10


def _sdr_check_budget_seconds(requested: object) -> int:
    """SDR test-connection's budget: HTTP ``/check``'s rule
    (:func:`~application_sdk.preflight.runner.check_budget_seconds`), and never
    past the activity's start-to-close less :data:`_SDR_BUDGET_MARGIN_SECONDS`."""
    ceiling = (
        int(_PREFLIGHT_START_TO_CLOSE.total_seconds()) - _SDR_BUDGET_MARGIN_SECONDS
    )
    return max(1, min(check_budget_seconds(requested), ceiling))


@dataclass
class _SdrBinding:
    handler: Handler
    app_name: str
    app_package: str = "app"


class _SecretStoreUnusable(Exception):
    """The customer's secret store cannot yield the credentials (a FATAL probe).

    Raised by :meth:`SdrCredentialSource.resolve` instead of resolving: the
    probe already proved resolution would fail or has nothing to resolve.
    Carries the probe's row, which the preflight activity turns into its
    ``NOT_READY`` verdict.
    """

    def __init__(self, result: SecretStoreCheckResult, row: PreflightCheck) -> None:
        super().__init__(result.message)
        self.result = result
        self.row = row


class SdrCredentialSource:
    """SDR's :class:`~application_sdk.preflight.runner.CredentialSource`.

    SDR (customer-infra) connectors receive their credential as an agent-json
    *reference*: the real secret lives in the customer's Dapr / K8s secret
    store and only the worker can dereference it (``secret-path``). A
    populated spec (``is_populated()``, the same population gate as
    :meth:`CredentialRef.resolve`; a sealed one is opened first and gated on
    what it holds) is resolved against the worker's secret
    store before the handler runs, into the same v3 ``[{key, value}]``
    :class:`HandlerCredential` list the handler gets over HTTP, so
    ``input.credentials`` round-trips identically however the credential
    arrived. An unpopulated or absent spec passes the input's own
    ``credentials`` through, so an empty spec never resolves to a bundle of
    empty strings.

    With ``probe_secret_store`` (preflight only) it first probes the store
    (:func:`check_secret_store_access`) and keeps the row on
    :attr:`secret_store_row` for :class:`SecretStoreCheck` to add. A FATAL
    probe raises :class:`_SecretStoreUnusable`. A non-fatal one reuses the
    bundle the probe already fetched, so a preflight costs one store
    round-trip, not two.

    Raises:
        DependencyUnavailableError: A reference is present but no secret store
            is available to dereference it — an infra failure, not an
            empty-credential state. Raising (rather than calling the handler
            with empty creds) avoids misattributing the failure as an auth
            error.
    """

    def __init__(
        self,
        agent_json: AgentCredentialSpec | None,
        credentials: list[HandlerCredential],
        *,
        probe_secret_store: bool = False,
    ) -> None:
        # A sealed spec is kept unopened: whether it is populated is decided
        # in resolve(), on the opened spec.
        self._agent_json = (
            agent_json if agent_json is not None and agent_json.is_populated() else None
        )
        self._credentials = credentials
        self._probe = probe_secret_store
        self.secret_store_row: PreflightCheck | None = None

    async def resolve(self) -> ResolvedCredentials:
        if self._agent_json is None:
            return ResolvedCredentials(credentials=list(self._credentials))
        # Open a sealed config here, in the activity: the probe below reads its
        # fields, and the workflow input that carried it stays ciphertext.
        agent_json = open_agent_spec(self._agent_json)
        if not agent_json.is_populated():
            # A sealed name-only placeholder: the input's own credentials, as
            # for a plaintext one.
            return ResolvedCredentials(credentials=list(self._credentials))
        infra = get_infrastructure()
        secret_store = infra.secret_store if infra is not None else None
        if self._probe:
            # SDR-only: verify the customer secret store first. A FATAL result
            # (the store is down, or the config can't reach a bundle) stops
            # here: resolving would itself raise, or has nothing to resolve. A
            # non-fatal one (a reachable store that resolved nothing) is kept
            # as a failed row, but the run goes on: every field falls back to
            # its literal value (see _substitute), so a customer who put raw
            # secrets directly in the workflow config can still connect.
            result = await check_secret_store_access(agent_json, secret_store)
            self.secret_store_row = _secret_store_check_row(result)
            if result.fatal:
                raise _SecretStoreUnusable(result, self.secret_store_row)
            if result.resolved is not None:
                return ResolvedCredentials(
                    credentials=HandlerCredential.list_from_raw(result.resolved)
                )
        if secret_store is None:
            if current_secret_mode() is SecretMode.ATLAN_VAULT:
                # Atlan Vault: the values travel in the sealed spec, and the
                # resolver never reads a store in that mode.
                raw = await resolve_agent_credential(agent_json, None)
                return ResolvedCredentials(
                    credentials=HandlerCredential.list_from_raw(raw)
                )
            raise DependencyUnavailableError(
                message="No secret store available to resolve SDR agent credentials",
                service="secret_store",
            )
        ref = CredentialRef(agent_spec=agent_json)
        raw = await CredentialResolver(secret_store).resolve_raw(ref) or {}
        return ResolvedCredentials(credentials=HandlerCredential.list_from_raw(raw))


class SecretStoreCheck:
    """SDR-only platform check: the secret-store row, first among the rows.

    The probe itself runs before the handler, inside
    :class:`SdrCredentialSource`, because its bundle is what the handler is
    called with. This check only places the row it recorded. It never
    downgrades: a non-fatal row is advisory, and a fatal one never reaches a
    handler verdict.
    """

    def __init__(self, source: SdrCredentialSource) -> None:
        self._source = source

    def reserve_seconds(self, remaining: float) -> float:
        return 0.0

    async def append(self, result: PreflightOutput, budget: RunBudget) -> bool:
        if self._source.secret_store_row is not None:
            result.checks.insert(0, self._source.secret_store_row)
        return False


class SdrStorageCheck(StoragePlatformCheck):
    """SDR's object-store platform check, for the test-connection UI.

    Probes the customer object stores (deployment store + upstream Atlan
    upload proxy) and appends one row per probed store, so they render as UI
    check rows beside the handler's own source and credential checks. A failed
    probe carries a typed leaf matched to the classifier bucket and store role
    (permission → ``AppPermissionDeniedError``, auth → ``AuthError``,
    deployment availability → ``SourceUnavailableError``, upstream availability
    → ``DependencyUnavailableError``) so the message, remediation and probe
    evidence surface in the UI and route to the right audience.

    No-op when not in SDR mode (``check_object_store_access`` returns ``[]``
    when ``ENABLE_ATLAN_UPLOAD`` is falsy). Unlike the gate's check it probes
    behind a ``NOT_READY`` verdict too: the person testing the connection
    wants every row. The probes run inside the run's budget: in SDR mode the
    check holds back :data:`_SDR_STORAGE_RESERVE_SECONDS` (at most half of
    what is left) from the handler's advertised budget, and probes still
    running when the budget ends are abandoned and reported as one
    unverified row (:data:`SDR_STORAGE_UNVERIFIED_CHECK_NAME`), which never
    changes the verdict. A failed store
    downgrades the verdict by the one storage rule
    (:func:`~application_sdk.preflight.platform.downgrade_on_storage_failure`,
    ``READY`` and ``PARTIAL`` both), pinning the banner and its message to the
    store that failed rather than the first failed row (a non-fatal
    secret-store row may come first). Never raises.
    """

    def reserve_seconds(self, remaining: float) -> float:
        # Only in SDR mode: outside it there is nothing to probe, and holding
        # time back would only shrink the handler's budget. Capped at half of
        # what is left, like the gate's, so a small budget still leaves the
        # handler most of it.
        from application_sdk.constants import (  # noqa: PLC0415 — read at call time so tests and SDR toggles see the live value
            ENABLE_ATLAN_UPLOAD,
        )

        if not ENABLE_ATLAN_UPLOAD:
            return 0.0
        return min(_SDR_STORAGE_RESERVE_SECONDS, remaining / 2)

    async def _append(self, result: PreflightOutput, budget: RunBudget) -> bool:
        start = time.monotonic()
        results = await _within_budget(
            check_object_store_access(get_infrastructure()), budget.remaining()
        )
        elapsed_ms = (time.monotonic() - start) * 1000.0
        if results is None:
            _append_storage_unverified(result, budget)
            return False
        if not results:
            return False

        # SDR mode confirmed (a worker is executing this activity), so the
        # deployment is reachable — surface that as the first check row.
        result.checks.insert(
            0,
            PreflightCheck(
                name=_SDR_REACHABLE_CHECK_NAME,
                passed=True,
                message=_SDR_REACHABLE_MESSAGE,
            ),
        )

        first_failed: PreflightCheck | None = None
        for probe in results:
            name = _OBJECT_STORE_CHECK_NAMES.get(
                probe.label, f"{probe.label} object store"
            )
            error: AppError | None = None
            if probe.passed:
                message = _OBJECT_STORE_SUCCESS_MESSAGES.get(
                    probe.label, "Configured object store is accessible."
                )
            else:
                # Simple, non-technical failure copy for the UI; the detailed
                # probe cause + engineer hint go to the worker log.
                message = _OBJECT_STORE_FAILURE_MESSAGES.get(
                    probe.label, "Configured object store is not accessible."
                )
                # A failed access probe on a row the customer is about to see is
                # not informational — warn, and actually carry the classifier's
                # engineer-facing hint (its only other reader is the boot path).
                logger.warning(
                    "SDR object-store check failed (%s): %s | hint: %s",
                    probe.label,
                    probe.message,
                    probe.hint or "(none)",
                )
                # Bucket+role → taxonomy leaf. suggested_action stays the
                # customer-facing next step; the engineer hint is logged above.
                # ``hint`` is passed only so the not-configured branch can use the
                # probe's own "add a Dapr component" guidance as the customer step.
                error = _object_store_failure(
                    label=probe.label,
                    error_class=probe.error_class,
                    binding_name=probe.binding_name,
                    message=message,
                    hint=probe.hint,
                )
            check = PreflightCheck(
                name=name,
                passed=probe.passed,
                message=message,
                error=error,
            )
            if not probe.passed and first_failed is None:
                first_failed = check
            result.checks.append(check)

        result.total_duration_ms += elapsed_ms
        if first_failed is None or first_failed.error is None:
            return False
        return downgrade_on_storage_failure(
            result, first_failed.error, message=first_failed.resolved_message
        )


#: Seconds of the run's budget SDR's object-store probes are held back for, out
#: of the handler's advertised budget (at most half of what is left).
_SDR_STORAGE_RESERVE_SECONDS = 15.0

#: Name of the advisory row written when the object-store probes did not
#: finish inside the run's budget.
SDR_STORAGE_UNVERIFIED_CHECK_NAME = "Object storage"


async def _within_budget(
    probe: Awaitable[list[ObjectStoreCheckResult]], seconds: float
) -> list[ObjectStoreCheckResult] | None:
    """Await *probe* for at most *seconds*; ``None`` if it did not finish.

    Not ``asyncio.wait_for``, which would await a cancelled probe: an
    unfinished one is cancelled and abandoned, as the runner abandons its
    handler call, so the activity answers at its budget.
    """
    task = asyncio.ensure_future(probe)
    if seconds <= 0:
        _abandon(task)
        return None
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
    except asyncio.CancelledError:
        _abandon(task)
        raise
    if done:
        return task.result()
    _abandon(task)
    return None


def _append_storage_unverified(result: PreflightOutput, budget: RunBudget) -> None:
    """Record that the object stores were not verified within the budget.

    A failed advisory row, never a downgrade: an unfinished probe is no
    evidence the store is broken, only that the run ran out of time.
    """
    message = (
        "Object storage was not verified: the test ran out of its "
        f"{budget.seconds:.0f}s budget before the storage checks finished."
    )
    logger.warning(
        "SDR object-store checks did not finish within the %.0fs budget; "
        "storage is unverified",
        budget.seconds,
    )
    result.checks.append(
        PreflightCheck(
            name=SDR_STORAGE_UNVERIFIED_CHECK_NAME,
            passed=False,
            message=message,
            error=AppTimeoutError(
                message=message,
                operation="sdr_storage_check",
                suggested_action=(
                    "Retry the test. If it keeps timing out, check the network "
                    "path from the runtime to its object store."
                ),
            ).to_failure_details(),
        )
    )


def _secret_store_check_row(result: SecretStoreCheckResult) -> PreflightCheck:
    """Build the secret-store preflight check row from a probe result.

    Name avoids the "SDR" acronym (the frontend spaces out capitals). The failure
    is a customer-owned secret store, so both leaf types route to the customer
    (audience=USER): a store outage is a SourceUnavailableError, while a config
    gap (e.g. a multi-key spec with no secret-path, where the store is never
    contacted) is a PreconditionError. Keyed off ``store_down``, not whether a
    fetch happened."""
    error: AppError | None = None
    if not result.passed:
        if result.store_down:
            error = SourceUnavailableError(
                message=result.message,
                suggested_action=result.suggested_action,
                source_type="secret store",
            )
        else:
            error = PreconditionError(
                message=result.message,
                suggested_action=result.suggested_action,
            )
    return PreflightCheck(
        name=result.check_name,
        passed=result.passed,
        message=result.message,
        error=error,
    )


def build_sdr_activities(
    handler: Handler,
    app_name: str,
    *,
    app_package: str = "app",
) -> list[Callable[..., Awaitable[Any]]]:
    """Build three Temporal activity callables bound to a Handler instance.

    Each activity builds a ``HandlerContext`` from the input's credentials (and
    the worker's secret store, if any) and binds it via ``bind_handler_context``
    (ContextVar-backed) for the duration of the call, ensuring concurrent
    activities on a shared handler cannot overwrite each other's context.

    ``test_auth`` and ``fetch_metadata`` resolve the callable through
    :func:`~application_sdk.handler._dispatch.resolve_handler_op`, the same
    helper the HTTP routes use, so a per-entrypoint
    ``app.<segment>.handler.<op>`` hook answers for ``input.entrypoint`` over SDR
    exactly as it does over HTTP. ``app_package`` names the package holding those
    modules, as it does for :func:`~application_sdk.handler.routes.register_handler_routes`;
    the worker uses the default ``app`` for both. ``preflight_check`` runs on the
    shared preflight runner (:func:`~application_sdk.preflight.runner.run_preflight`)
    through :class:`~application_sdk.preflight.transport.InProcessPreflightTransport`,
    which resolves the same hook, so it too honours
    ``app.<segment>.handler.preflight_check``. Its budget is the input's
    ``timeout_seconds``, clamped as HTTP ``/check`` clamps it and kept inside the
    activity's start-to-close (:func:`_sdr_check_budget_seconds`). SDR asks for
    the input's tiers (every tier unless the caller names them) and never
    probes ``warmup``: an untiered request never does, on HTTP either, so it
    never answers ``PENDING``.

    Credentials come from :class:`SdrCredentialSource`, SDR's one credential
    source: an ``agent_json`` reference (SDR / customer-infra connections,
    where the credential is a ``secret-path`` reference the worker
    dereferences via its own secret store) is resolved to concrete
    ``HandlerCredential``s *before* binding the context; inputs without one
    (the HTTP / direct path and non-SDR callers) pass their already-resolved
    ``credentials`` through unchanged. ``preflight_check`` also registers
    SDR's two platform checks, :class:`SecretStoreCheck` and
    :class:`SdrStorageCheck`. Every context carries the app's
    :class:`~application_sdk.handler.context.AppIdentity`.

    Each activity fails through
    :func:`~application_sdk.execution._temporal._failure_wire._translate_activity_failures`,
    the translation the ``@task`` wrapper applies: a typed ``AppError`` reaches
    the workflow as an ``ApplicationError`` carrying its ``FailureDetails``
    envelope and its own retryability, and every failure's message and cause
    chain are redacted before they reach history.

    Activities registered here have closure access to ``handler``; they
    are resolved by name from the workflows in :data:`SDR_WORKFLOWS`.
    """
    binding = _SdrBinding(handler=handler, app_name=app_name, app_package=app_package)
    app = worker_app_identity(app_name)
    transport = InProcessPreflightTransport(handler, app_package=app_package)

    @activity.defn(name=SDR_TEST_AUTH_ACTIVITY)
    @_translate_activity_failures
    async def test_auth(input: AuthInput) -> AuthOutput:
        input.credentials = (
            await SdrCredentialSource(input.agent_json, input.credentials).resolve()
        ).credentials
        run_test_auth = resolve_handler_op(
            binding.handler,
            "test_auth",
            input.entrypoint,
            app_package=binding.app_package,
        )
        with bind_invocation_context(app, input.credentials) as context:
            return await run_test_auth(input, context)

    @activity.defn(name=SDR_PREFLIGHT_ACTIVITY)
    @_translate_activity_failures
    async def preflight_check(input: PreflightInput) -> PreflightOutput:
        # One crash boundary for the whole surface: a raise anywhere on this
        # path — the secret-store probe, credential resolution, or the handler
        # itself — must reach the funnel's denominator, not only the handler
        # call. emit_preflight_crash_outcome declines typed client-input
        # errors itself, so a wrong credential stays a verdict, not a crash.
        try:
            return await _preflight_check_body(input)
        except Exception as e:
            emit_preflight_crash_outcome(
                logger,
                binding.app_name,
                e,
                surface=PreflightSurface.SDR,
                entrypoint=input.entrypoint,
            )
            raise

    async def _preflight_check_body(input: PreflightInput) -> PreflightOutput:
        # SDR's three plugins on the shared preflight runner (FND-4114): the
        # same budget, cancellation, typed-output check, row redaction, tier
        # filter and per-entrypoint hook resolution as the gate and HTTP.
        credentials = SdrCredentialSource(
            input.agent_json, input.credentials, probe_secret_store=True
        )
        platform_checks = (SecretStoreCheck(credentials), SdrStorageCheck())
        budget = RunBudget(
            seconds=_sdr_check_budget_seconds(input.timeout_seconds),
            started=time.monotonic(),
        )
        run = await run_preflight(
            transport,
            app=app,
            budget=budget,
            tiers=input.tiers,
            credentials=credentials,
            build_input=lambda resolved, handler_budget: input.model_copy(
                update={
                    "credentials": resolved.credentials,
                    "timeout_seconds": handler_budget,
                }
            ),
            platform_checks=platform_checks,
        )
        if isinstance(run, Verdict):
            output = run.output
        elif isinstance(run, CredentialsFailed) and isinstance(
            run.exc, _SecretStoreUnusable
        ):
            # The store cannot yield the credentials: a NOT_READY verdict about
            # the customer's store, not a crash. The handler never ran, so the
            # platform rows are added here, as the runner would after a verdict.
            output = PreflightOutput(
                status=PreflightStatus.NOT_READY,
                message=run.exc.result.message,
                error=run.exc.row.error,
                checks=[],
            )
            for check in platform_checks:
                await check.append(output, budget)
        else:
            # A handler raise or untyped return, a budget overrun (TIMEOUT),
            # rows outside the tiers, or credentials that would not resolve:
            # the activity's crash boundary records it and the failure wire
            # carries its category.
            raise run.exc
        emit_preflight_check_outcome(
            logger,
            binding.app_name,
            output,
            surface=PreflightSurface.SDR,
            entrypoint=input.entrypoint,
        )
        return output

    @activity.defn(name=SDR_FETCH_METADATA_ACTIVITY)
    @_translate_activity_failures
    async def fetch_metadata(input: MetadataInput) -> MetadataOutput:
        input.credentials = (
            await SdrCredentialSource(input.agent_json, input.credentials).resolve()
        ).credentials
        input = mirror_template_key(input)
        run_fetch_metadata = resolve_handler_op(
            binding.handler,
            "fetch_metadata",
            input.entrypoint,
            app_package=binding.app_package,
        )
        with bind_invocation_context(app, input.credentials) as context:
            return await run_fetch_metadata(input, context)

    return [test_auth, preflight_check, fetch_metadata]
