"""The handler HTTP surface: ``/workflows/v1/auth``, ``/check`` and ``/metadata``.

One implementation, registered by both the worker's handler service
(``application_sdk.handler.service``) and the consolidated API host
(:func:`application_sdk.build_asgi_app`), so an app's handler answers the
same way on either surface: the same request contract (422 on a malformed body
or one that fails its typed contract), credential normalisation,
per-entrypoint dispatch, error boundary, ``AppError.category`` → HTTP status
mapping and response envelope.

Moved verbatim from ``application_sdk.handler.service``, and behaves exactly as
it did there (including its logger name and every log line) except for two
deliberate fixes. First, every response-body text field that can carry exception or
handler text — an error's ``detail``, the envelope ``message``, ``AuthOutput.message``,
each preflight check's and the verdict's message, a warmup's ``source_state`` —
passes through :func:`~application_sdk.errors.base.redact_secrets` as the body
is built, so a DSN password in an ``AuthError`` no longer reaches the caller
(the log was already redacted). Models are never mutated; only the JSON body is.
Second, the request body is read with :func:`read_json_object`, so a body
that is not valid JSON, or is valid JSON but not an object, answers the same 422
envelope as a body that fails its typed contract (``Invalid request: body``,
never echoing the body) instead of a bare 500, on both surfaces.
Since then, a handler raise on ``/auth`` and ``/metadata`` answers the same
failure envelope ``/check`` does (:func:`_failure_envelope`: ``success``,
``message``, ``detail``, the typed ``error``), not a bare ``{"detail"}``; the
status and ``detail`` are unchanged.
The other differences are the seams a thin package needs:

* ``app_package`` names the package holding per-entrypoint handler modules
  (``app`` on the worker, e.g. ``atlan_mysql_api`` on the host);
* preflight outcome rows go through a :class:`PreflightObserver` — both
  record the same :class:`~application_sdk.preflight.outcome.OutcomeRow`; the
  worker logs it through the structured logger, the host through
  :func:`~application_sdk._logging.get_logger`'s;
* the request normalization is injected (``normalize``): both surfaces pass one
  built from the app's generated credential forms.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from typing import Any, Final, Protocol, cast
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from application_sdk._logging import get_logger
from application_sdk.credentials.ingress import lift_agent_json
from application_sdk.errors import FailureCategory
from application_sdk.errors.base import (
    AppError,
    redact_and_cap,
    redact_secrets,
    redact_wire_value,
    safe_traceback,
    sanitize_cause_repr,
)
from application_sdk.errors.leaves import InternalError
from application_sdk.errors.wire import FailureDetails
from application_sdk.handler._dispatch import (  # noqa: F401 — re-exported for existing importers
    _ENTRYPOINT_NAME_RE,
    HandlerFn,
    _discover_handler_fn,
    _import_optional_app_module,
    entrypoint_module_segment,
    mirror_template_key,
    resolve_handler_op,
)
from application_sdk.handler._warmup import (
    bounded_warmup_probe,
    warmup_ceiling_seconds,
    warmup_probe_timeout_seconds,
    warmup_unavailable_error,
)
from application_sdk.handler.base import Handler, HandlerError
from application_sdk.handler.context import (
    AppIdentity,
    HandlerContext,
    SecretStore,
    bind_handler_context,
)
from application_sdk.handler.contracts import (
    AuthInput,
    CheckTier,
    HandlerCredential,
    MetadataInput,
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    WarmupInput,
    WarmupObservation,
    WarmupState,
    normalize_credentials,
    unverifiable_preflight_result,
)
from application_sdk.handler.request_contract import (
    RequestContractError,
    read_json_object,
    validate_request,
)
from application_sdk.preflight.outcome import (
    APP_NAME_KEY,
    ENTRYPOINT_KEY,
    FAILURE_AUDIENCE_KEY,
    FAILURE_MESSAGE_KEY,
    FAILURE_SUGGESTED_ACTION_KEY,
    OUTCOME_KEY,
    PREFLIGHT_CHECK_EVENT,
    REASON_KEY,
    REQUEST_ID_KEY,
    OutcomeRow,
    PreflightRowOutcome,
    PreflightSurface,
    _is_client_fault,
)
from application_sdk.preflight.runner import (
    RequestCredentials,
    RunBudget,
    Verdict,
    check_budget_seconds,
    run_preflight,
)
from application_sdk.preflight.transport import InProcessPreflightTransport

__all__ = [
    "AUTH_TEST_EVENT",
    "METADATA_FETCH_EVENT",
    "has_warmup",
    "include_app_routers_on",
    "LoggingPreflightObserver",
    "PreflightObserver",
    "register_handler_routes",
]


# Named for application_sdk.handler.service, not this module: this code moved
# from there and keeps its logger name, so every log line (and any query or
# alert on it) is unchanged.
logger = get_logger("application_sdk.handler.service")

#: The outcome rows of the setup form's ``/auth`` and ``/metadata`` calls, the
#: siblings of ``PREFLIGHT_CHECK_EVENT``. Same strings as in
#: ``application_sdk.observability.events``; dashboards match on them.
AUTH_TEST_EVENT: Final = "Auth test outcome"
METADATA_FETCH_EVENT: Final = "Metadata fetch outcome"


def _log_route_outcome(
    event: str,
    *,
    app_name: str,
    entrypoint: str,
    request_id: str,
    outcome: str,
    failure: FailureDetails | None,
    reason: str | None = None,
    level: str = "info",
) -> None:
    """Log one ``/auth`` or ``/metadata`` outcome row, its attributes as ``extra``.

    ``reason`` is the failure's code, else the ``reason`` given, else
    ``outcome``. ``entrypoint`` is ``"<implicit>"`` when empty, as on the
    preflight row. The ``failure.*`` fields are present only for a typed
    failure, redacted and capped as on the preflight row.
    """
    row: dict[str, Any] = {
        APP_NAME_KEY: app_name,
        ENTRYPOINT_KEY: entrypoint or "<implicit>",
        REQUEST_ID_KEY: request_id,
        OUTCOME_KEY: outcome,
        REASON_KEY: failure.code if failure is not None else reason or outcome,
    }
    if failure is not None:
        row[FAILURE_AUDIENCE_KEY] = failure.audience.value
        row[FAILURE_MESSAGE_KEY] = redact_and_cap(failure.message)
        if failure.suggested_action:
            row[FAILURE_SUGGESTED_ACTION_KEY] = redact_and_cap(failure.suggested_action)
    getattr(logger, level)(event, extra=row)


_CATEGORY_TO_HTTP: dict[FailureCategory, int] = {
    FailureCategory.AUTH: 401,
    FailureCategory.PERMISSION: 403,
    FailureCategory.NOT_FOUND: 404,
    FailureCategory.ALREADY_EXISTS: 409,
    FailureCategory.INVALID_INPUT: 400,
    FailureCategory.PRECONDITION: 412,
    FailureCategory.RATE_LIMITED: 429,
    FailureCategory.TIMEOUT: 504,
    FailureCategory.SOURCE_UNAVAILABLE: 503,
    FailureCategory.DEPENDENCY_UNAVAILABLE: 503,
    FailureCategory.RESOURCE_EXHAUSTED: 503,
    FailureCategory.DATA_INTEGRITY: 500,
    FailureCategory.INTERNAL: 500,
    FailureCategory.UNIMPLEMENTED: 501,
    FailureCategory.CANCELLED: 499,  # client-closed-request (nginx convention)
}


def _app_error_to_http_status(exc: AppError) -> int:
    return _CATEGORY_TO_HTTP.get(exc.category, 500)


def _route_failure(
    e: Exception,
    what: str,
    app_name: str,
    request_id: str,
    *,
    honor_handler_error_status: bool = True,
) -> int:
    """Log a route's failure once and return the HTTP status it answers with.

    The one error boundary every route shares. ``what`` names the operation
    (``"Auth test"``, ``"Metadata fetch"``, ...) and leads the log line:

    - ``HandlerError`` keeps its own ``http_status`` (unless
      ``honor_handler_error_status`` is false; ``/warmup`` never honoured it).
      TODO(E013): Deprecated path — HandlerError is an
      AppError subclass, so it is matched first to preserve http_status.
      Remove once all connector subclasses raise typed AppError leaves.
      See .claude/skills/typed-failures/references/typed-error-prescription.md
      §5 (HandlerError row).
    - Any other ``AppError`` maps through its ``category``
      (:data:`_CATEGORY_TO_HTTP`).
    - Anything else is unexpected: 500.

    Callers let a deliberate ``HTTPException`` (e.g. a 400 for a malformed
    entrypoint name) pass through before calling this.
    """
    if isinstance(e, AppError):
        # conformance: ignore[L009] boundary handler logs the redacted exception and traceback plus request_id then answers with a sanitized response; the log is the only server-side record.
        logger.error(
            "%s failed for app %s (request %s): %s\n%s",
            what,
            app_name,
            request_id,
            sanitize_cause_repr(e),
            safe_traceback(e),
        )
        if honor_handler_error_status and isinstance(e, HandlerError):
            return e.http_status
        return _app_error_to_http_status(e)
    # conformance: ignore[L009] boundary handler logs the redacted exception and traceback plus request_id then answers with a fixed message, never the exception text.
    logger.error(
        "%s failed unexpectedly for app %s (request %s): %s\n%s",
        what,
        app_name,
        request_id,
        sanitize_cause_repr(e),
        safe_traceback(e),
    )
    return 500


@contextmanager
def _http_error_boundary(
    what: str,
    app_name: str,
    request_id: str,
    *,
    honor_handler_error_status: bool = True,
) -> Iterator[None]:
    """Turn a raise inside the block into a sanitized ``HTTPException``.

    Status from :func:`_route_failure`. The detail is the redacted error message
    for an ``AppError`` and a fixed ``"Internal server error"`` for anything
    else, so an unexpected exception's text never reaches the caller. An
    ``HTTPException`` raised inside the block is already client-facing and
    passes through unchanged.

    ``honor_handler_error_status`` keeps a route's existing contract for the
    deprecated ``HandlerError``: when true (auth, metadata) it answers with the
    error's own ``http_status`` and ``str(e)`` (``[CODE] message | ...``); when
    false (warmup) it is treated like any ``AppError``: category status and
    ``e.message``.
    """
    try:
        yield
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — _route_failure logs the failure and the route answers it as an HTTPException
        status = _route_failure(
            e,
            what,
            app_name,
            request_id,
            honor_handler_error_status=honor_handler_error_status,
        )
        if not isinstance(e, AppError):
            detail = "Internal server error"
        elif honor_handler_error_status and isinstance(e, HandlerError):
            detail = redact_secrets(str(e))
        else:
            detail = redact_secrets(e.message)
        raise HTTPException(status_code=status, detail=detail) from None


def _normalize_preflight_request(
    body: dict[str, Any],
    *,
    normalize: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Normalize preflight-specific compatibility fields before validation.

    ``normalize`` is the credential normalization to apply (``None`` =
    :func:`normalize_credentials` with the contracts default key set).
    """
    normalized = (normalize or normalize_credentials)(lift_agent_json(body))
    has_metadata = "metadata" in normalized and normalized["metadata"] is not None
    has_connection_config = (
        "connection_config" in normalized
        and normalized["connection_config"] is not None
    )

    if has_metadata and not has_connection_config:
        return {**normalized, "connection_config": normalized["metadata"]}
    if has_connection_config and not has_metadata:
        return {**normalized, "metadata": normalized["connection_config"]}
    return normalized


def _redacted_error(error: dict[str, Any]) -> dict[str, Any]:
    """A serialized ``FailureDetails`` with every string in it redacted.

    ``FailureDetails`` redacts ``message`` and ``suggested_action`` and rejects
    secret-named ``evidence`` keys, but keeps evidence values: a field such as
    ``failure_reason`` can still hold a DSN. Applied to the response copy only.
    """
    return cast("dict[str, Any]", redact_wire_value(error))


def _summarize_check(check: PreflightCheck) -> dict[str, Any]:
    """One check as the HTTP caller sees it.

    ``cause_repr`` is the exception text behind a typed error. It stays in the
    server log and the Temporal payload; an HTTP caller gets the typed fields.
    """
    dumped = check.model_dump(
        mode="json", exclude_none=True, exclude={"error": {"cause_repr"}}
    )
    # The -1.0 "not measured" sentinel belongs to the telemetry row
    # (check_matrix), not to this display payload — the frontend should see
    # no duration rather than a negative one.
    if dumped.get("duration_ms", 0) < 0:
        del dumped["duration_ms"]
    # The default tier stays off the wire, as in PreflightCheck.to_wire, so an
    # app that never tiers its checks answers exactly as before tiers existed.
    if check.tier is CheckTier.PREFLIGHT:
        del dumped["tier"]
    if "error" in dumped:
        dumped["error"] = _redacted_error(dumped["error"])
    dumped["message"] = redact_secrets(check.resolved_message)
    if check.resolved_suggested_action:
        dumped["suggested_action"] = redact_secrets(check.resolved_suggested_action)
    return dumped


def _preflight_response(
    result: PreflightOutput, *, success: bool | None = None
) -> dict[str, Any]:
    """The ``/workflows/v1/check`` body for a verdict.

    ``data`` is the v2 map the SageV2 widget iterates: one camelCase key per
    check with ``success`` and, because the widget renders
    ``checkResult.success ? successMessage : failureMessage`` with no fallback,
    both message fields (DBBI-665, WARE-1250). Envelope ``success`` means
    "preflight executed", not "every check passed": the widget short-circuits
    on ``!response.success`` and would otherwise render every PARTIAL or
    NOT_READY verdict as a blank failure. The canonical verdict lives under
    ``preflight``.
    """
    data: dict[str, Any] = {}
    for check in result.checks:
        key = check.name[0].lower() + check.name[1:]
        msg = redact_secrets(check.resolved_message or "")
        data[key] = {
            "success": check.passed,
            "message": msg,
            "successMessage": msg if check.passed else "",
            "failureMessage": "" if check.passed else msg,
        }
    response = _wrap_response(
        data,
        message=redact_secrets(
            result.message or f"Preflight check {result.status.value}"
        ),
        success=(len(result.checks) > 0 or result.status is PreflightStatus.PENDING)
        if success is None
        else success,
    )
    response["preflight"] = _preflight_runtime_summary(result)
    return response


def _preflight_failure_response(
    exc: AppError, app_name: str, status_code: int, detail: str | None = None
) -> JSONResponse:
    """The ``/workflows/v1/check`` body when the handler raised instead of returning.

    A raise used to leave the caller with an HTTP status and a string. It now
    carries the same verdict shape a returned ``NOT_READY`` does, built the way
    the gate builds it: ``status`` is ``not_ready`` and one ``preflightVerdict``
    check carries the raise as typed ``FailureDetails`` — the leaf's own for a
    typed raise, ``InternalError`` with ``classification_pending`` for a crash.
    So the status says the source was not verified while the check says who
    must act. The HTTP status is unchanged. ``detail`` is the typed leaf's own
    message, never ``str(exc)``: for an ``AppError`` that is the same string as
    before, for the deprecated ``HandlerError`` it drops the ``[CODE]`` prefix
    and the ``handler=`` / ``app=`` suffix, which stay in the server log. The
    raw exception text never reaches the body: ``cause_repr`` is dropped before
    the verdict is rendered, because after secret redaction it still names the
    caller's hosts and accounts, and the untyped path passes a fixed ``detail``.
    """
    return JSONResponse(
        status_code=status_code,
        content=_preflight_failure_body(exc, app_name, detail),
    )


def _preflight_failure_body(
    exc: AppError, app_name: str, detail: str | None = None
) -> dict[str, Any]:
    """The body :func:`_preflight_failure_response` sends.

    The shared :func:`_failure_envelope`, with ``data`` and ``preflight`` filled
    from the unverifiable verdict the SageV2 widget renders.
    """
    output = unverifiable_preflight_result(exc, app_name, include_cause=False)
    return {
        **_failure_envelope(output, detail),
        **_preflight_response(output, success=False),
    }


def _failure_envelope(
    unverified: PreflightOutput, detail: str | None = None
) -> dict[str, Any]:
    """The body every credential route answers a handler raise with.

    ``/auth``, ``/check`` and ``/metadata`` all answer a raise with this
    envelope, so a caller reads the same ``error`` (the typed, redacted
    ``FailureDetails``: ``code``, ``audience``, ``retryable``,
    ``suggested_action``) whichever route failed. ``success`` is false and
    ``data`` is ``None``; ``/check`` overlays its verdict ``data`` and
    ``preflight``.

    ``unverified`` is :func:`unverifiable_preflight_result` for the raise, built
    with ``include_cause=False``: its one check carries the leaf's own details,
    or an ``InternalError`` when the leaf cannot build them, so this never
    raises. ``detail`` is kept for callers that read the pre-envelope
    ``{"detail": ...}`` body; it defaults to the error message.
    """
    failure = unverified.checks[0].error
    message = redact_secrets(unverified.message)
    return {
        "success": False,
        "message": message,
        "data": None,
        "detail": redact_secrets(detail) if detail is not None else message,
        "error": (
            _redacted_error(failure.model_dump(mode="json", exclude_none=True))
            if failure is not None
            else None
        ),
    }


def _route_failure_response(
    e: Exception,
    what: str,
    app_name: str,
    request_id: str,
    *,
    component: str,
    event: str,
    entrypoint: str,
) -> JSONResponse:
    """The ``/auth`` and ``/metadata`` answer to a handler raise.

    Status and ``detail`` are what :func:`_http_error_boundary` answered before:
    the category status (a ``HandlerError``'s own ``http_status``) and the
    redacted message (``str(e)`` for a ``HandlerError``, a fixed
    ``"Internal server error"`` for an untyped raise). The body is the shared
    :func:`_failure_envelope`, so the raise is typed for the caller as it is on
    ``/check``: an untyped raise is an ``InternalError`` with
    ``classification_pending``, never its own text.

    Also logs the route's ``event`` row for the raise: ``client_fault`` at INFO
    for a client-input error, ``crashed`` at ERROR otherwise, as on ``/check``.
    """
    status = _route_failure(e, what, app_name, request_id)
    if isinstance(e, AppError):
        typed: AppError = e
        detail = redact_secrets(str(e) if isinstance(e, HandlerError) else e.message)
    else:
        # No ``cause``: this error exists only to type the body, which never
        # renders a cause. The raise itself is logged above by _route_failure.
        typed = InternalError(
            message=f"{what} could not complete due to an internal error.",
            app_name=app_name,
            retryable=False,
            component=component,
            classification_pending=True,
        )
        detail = "Internal server error"
    # Built before the row: it never raises, where a bare to_failure_details() can.
    unverified = unverifiable_preflight_result(typed, app_name, include_cause=False)
    client_fault = _is_client_fault(e)
    _log_route_outcome(
        event,
        app_name=app_name,
        entrypoint=entrypoint,
        request_id=request_id,
        outcome=(
            PreflightRowOutcome.CLIENT_FAULT
            if client_fault
            else PreflightRowOutcome.CRASHED
        ).value,
        failure=unverified.checks[0].error,
        level="info" if client_fault else "error",
    )
    return JSONResponse(
        status_code=status, content=_failure_envelope(unverified, detail)
    )


def _preflight_runtime_summary(result: PreflightOutput) -> dict[str, Any]:
    """Runtime metadata kept outside the SageV2 ``data`` map.

    ``status`` is the verdict (``ready`` / ``not_ready`` / ``partial``, and
    ``pending`` on a tiered request whose warmup-tier checks have not run);
    ``not_ready`` means blocked. Per-check ``message``/``suggested_action`` follow
    the precedence rule (typed ``error`` wins). Consumed for display/diagnostics.
    """
    summary: dict[str, Any] = {
        "status": result.status.value,
        "message": redact_secrets(result.message),
        "total_duration_ms": result.total_duration_ms,
        "checks": [_summarize_check(check) for check in result.checks],
    }
    # ``warmup`` is present exactly when it explains the verdict: always on
    # PENDING (``null`` when warmup was not probed), and whenever an observation
    # was taken. An untiered request never has one, so its body is unchanged.
    if result.status is PreflightStatus.PENDING or result.warmup is not None:
        summary["warmup"] = (
            _warmup_body(result.warmup) if result.warmup is not None else None
        )
    return summary


def _warmup_body(observation: WarmupObservation) -> dict[str, Any]:
    """An observation as the HTTP caller sees it.

    ``source_state`` is the handler's own free text, so it is redacted here, at
    the response boundary, like every other handler-authored string in a body.
    """
    body = observation.model_dump(mode="json", exclude_none=True)
    if body.get("source_state"):
        body["source_state"] = redact_secrets(body["source_state"])
    return body


def _with_warmup_verdict(
    result: PreflightOutput,
    observation: WarmupObservation | None,
    app_name: str,
    *,
    warmup_pending: bool,
) -> PreflightOutput:
    """*result* with the warmup folded into a tiered ``/check`` verdict.

    ``NOT_READY`` always wins. An ``UNAVAILABLE`` observation is a ``NOT_READY``
    of its own, attributed to the source. Otherwise, when the ``WARMUP``-tier
    checks did not run (``warmup_pending``), the verdict is ``PENDING`` and
    carries the observation that explains why, or ``None`` when warmup was not
    probed. No placeholder rows: the UI shows one line for the source compute.
    """
    if result.status is PreflightStatus.NOT_READY:
        return result.model_copy(update={"warmup": observation})
    if observation is not None and observation.state is WarmupState.UNAVAILABLE:
        error = warmup_unavailable_error(observation, app_name)
        return result.model_copy(
            update={
                "status": PreflightStatus.NOT_READY,
                "message": error.message,
                "error": error.to_failure_details(),
                "warmup": observation,
            }
        )
    if warmup_pending:
        return result.model_copy(
            update={"status": PreflightStatus.PENDING, "warmup": observation}
        )
    return result


def _check_input(
    preflight_input: PreflightInput,
    tiers: frozenset[CheckTier],
    handler_budget: int,
) -> PreflightInput:
    """The input the handler gets: the request's, for *tiers*, told its budget."""
    return preflight_input.model_copy(
        update={"tiers": tiers, "timeout_seconds": handler_budget}
    )


def _wrap_response(
    data: dict[str, Any] | list[Any],
    *,
    message: str = "",
    success: bool = True,
) -> dict[str, Any]:
    """Wrap response data in the standard envelope: {success, message, data}.

    ``message`` is omitted from the response when empty to match the legacy
    /credentials/query format expected by the frontend filter widgets.
    """
    result: dict[str, Any] = {"success": success, "data": data}
    if message:
        result["message"] = message
    return result


def _validated_entrypoint(name: str) -> str:
    """Return the per-entrypoint name to dispatch to, or ``""`` when none is sent.

    The orchestrator resolves the exact entry-point name (e.g.
    ``asset-export-advanced``) from the Global Marketplace app catalog and
    sends it in the ``entrypoint`` field, so resolution is a direct,
    deterministic reference — there is no parsing, filesystem glob, or
    suffix-matching of the legacy ``connector`` string. The name becomes part
    of a module path (``app.<segment>.handler`` / ``.core``), so we validate
    its format and otherwise use it verbatim.

    - **Empty / absent** → ``""``: single-entrypoint apps send no ``entrypoint``
      and fall through to the app-level ``Handler`` instance, 1:1 with today's
      behavior.
    - **Non-empty but malformed** → ``HTTPException(400)``: a bad name is a
      client error, not a silent fall-back to the default entrypoint. This
      keeps the auth/check/metadata routes consistent with
      ``/workflows/v1/manifest`` and the input-contract route, which already
      reject malformed names with 400.
    """
    if not name:
        return ""
    if not _ENTRYPOINT_NAME_RE.match(name):
        raise HTTPException(status_code=400, detail="Invalid entrypoint name")
    return name


class PreflightObserver(Protocol):
    """Where the ``/check`` route reports a verdict or a crash: the row's sink.

    Every implementation records the same row,
    :class:`~application_sdk.preflight.outcome.OutcomeRow`, built by
    :meth:`~application_sdk.preflight.outcome.OutcomeRow.for_verdict` or
    :meth:`~application_sdk.preflight.outcome.OutcomeRow.for_crash`; only the
    sink differs. The worker's handler service passes one backed by the
    structured logger's ``emit_preflight_check_outcome`` /
    ``emit_preflight_crash_outcome`` (the setup funnel's rows). The API host
    has no structured logger and uses :class:`LoggingPreflightObserver`.
    """

    def outcome(
        self, result: PreflightOutput, *, entrypoint: str, request_id: str
    ) -> None: ...

    def crash(
        self, exc: BaseException, *, entrypoint: str, request_id: str
    ) -> None: ...


class LoggingPreflightObserver:
    """Default observer: the ``Preflight check outcome`` row, through the SDK logger.

    The same :class:`~application_sdk.preflight.outcome.OutcomeRow` the
    worker records for the HTTP surface, at the same level, passed as
    ``extra=`` so it works with either logger :func:`get_logger` returns: the
    structured logger spreads it into the row's attributes, and the stdlib
    logger of an api-only install sets them on the record.
    """

    def __init__(self, app_name: str) -> None:
        self._app_name = app_name

    def outcome(
        self, result: PreflightOutput, *, entrypoint: str, request_id: str
    ) -> None:
        _log_outcome_row(
            OutcomeRow.for_verdict(
                result,
                self._app_name,
                surface=PreflightSurface.HTTP,
                entrypoint=entrypoint,
                request_id=request_id,
            )
        )

    def crash(self, exc: BaseException, *, entrypoint: str, request_id: str) -> None:
        _log_outcome_row(
            OutcomeRow.for_crash(
                exc,
                self._app_name,
                surface=PreflightSurface.HTTP,
                entrypoint=entrypoint,
                request_id=request_id,
            )
        )


def _log_outcome_row(row: OutcomeRow) -> None:
    """Log *row* at its interactive level, its attributes as ``extra``."""
    emit = getattr(logger, row.interactive_level())
    emit(PREFLIGHT_CHECK_EVENT, extra=row.attributes())


def has_warmup(handler: Handler, entrypoint: str, app_package: str = "app") -> bool:
    """Whether the entry point has a warmup probe of its own (its module hook,
    or an app handler that overrides ``Handler.warmup``)."""
    if (
        entrypoint
        and _discover_handler_fn(entrypoint, app_package, "warmup") is not None
    ):
        return True
    return type(handler).warmup is not Handler.warmup


def register_handler_routes(
    app: FastAPI,
    handler: Handler,
    *,
    app_name: str,
    app_package: str = "app",
    secret_store: SecretStore | None = None,
    observer: PreflightObserver | None = None,
    include_app_routers: bool = True,
    warmup_ceiling: float | None = None,
    warmup_probe_timeout: float | None = None,
    normalize: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """Register the auth / check / metadata routes and the 422 contract handler on ``app``.

    Args:
        app: The FastAPI app to register on.
        handler: The app's :class:`Handler` instance (``DefaultHandler`` if none).
        app_name: The app's name, stamped on the request context and every log line.
        app_package: Package holding per-entrypoint ``<segment>.handler`` modules.
        secret_store: Backs ``HandlerContext.get_secret``; ``None`` on the API host.
        observer: Receives ``/check`` verdicts and crashes; logs when ``None``.
        include_app_routers: Also serve ``handler.routers()`` now. A caller that
            registers more SDK routes afterwards passes ``False`` and calls
            :func:`include_app_routers` last, so the collision check sees them.
        warmup_ceiling: The app's ``preflight_warmup_ceiling_seconds`` (``None``
            for the default). Clamped by the same function the gate uses.
        warmup_probe_timeout: The app's ``preflight_warmup_probe_timeout_seconds``.
        normalize: The credential normalization every route applies to the
            request body. ``None`` (the API host) uses
            :func:`normalize_credentials` with the contracts default key set.
            Both surfaces pass one that adds the top-level fields of the
            app's generated credential forms to that set; the worker's also
            honours the deprecated ``service._CREDENTIAL_KEYS`` /
            ``service._normalize_credentials`` rebinds until v4.0.0.
    """
    _secret_store = secret_store
    _normalize = normalize or normalize_credentials
    # The warmup tier's two numbers, clamped by the same functions the gate
    # uses so the route and the gate cannot disagree about them.
    _warmup_ceiling, _ = warmup_ceiling_seconds(warmup_ceiling)
    _warmup_probe_timeout, _ = warmup_probe_timeout_seconds(
        warmup_probe_timeout, _warmup_ceiling
    )
    observer = observer or LoggingPreflightObserver(app_name)
    # One way into the handler for /check and /warmup: per-entrypoint module
    # hooks first, then the Handler method, as on the gate and SDR.
    transport = InProcessPreflightTransport(handler, app_package=app_package)

    @app.exception_handler(RequestContractError)
    async def _handle_request_contract_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        """Turn a request-body contract failure into a 422 naming the field.

        Pydantic's ``input`` and ``ctx`` are omitted -- the rejected value can
        be a credential, and the field path plus the reason is what a caller
        can act on.
        """
        validation_error = (
            exc.validation_error if isinstance(exc, RequestContractError) else None
        )
        errors = (
            validation_error.errors(
                include_url=False, include_input=False, include_context=False
            )
            if validation_error is not None
            else []
        )
        detail = [
            {
                "field": ".".join(str(part) for part in error["loc"]),
                "message": error["msg"],
                "type": error["type"],
            }
            for error in errors
        ]
        fields = ", ".join(item["field"] for item in detail if item["field"]) or "body"
        logger.warning(
            "Rejected a malformed request to %s for app %s: invalid field(s) %s",
            request.url.path,
            app_name,
            fields,
        )
        return JSONResponse(
            status_code=422,
            content={
                "success": False,
                "message": f"Invalid request: {fields}",
                "detail": detail,
            },
        )

    def _create_context(credentials: list[HandlerCredential]) -> HandlerContext:
        return HandlerContext(
            app_name=app_name,
            request_id=uuid4(),
            started_at=datetime.now(UTC),
            _credentials=credentials,
            _secret_store=_secret_store,
        )

    async def _run_checks(
        preflight_input: PreflightInput,
        tiers: frozenset[CheckTier],
        credentials: list[HandlerCredential],
        context: HandlerContext,
    ) -> PreflightOutput:
        """Run the handler's checks for *tiers* on the shared preflight runner.

        The runner owns the budget (:func:`~application_sdk.preflight.runner.check_budget_seconds`), probe
        cancellation, the typed-output check, row redaction and the tier
        filter, exactly as on the gate and SDR. This route has no platform
        checks and no steps of its own, and its credentials are the request's.
        Anything but a verdict is raised, so the route's one error boundary
        answers it: a raise with the handler's own category, a budget overrun
        as TIMEOUT (504), rows outside the tiers or an untyped return as
        INTERNAL (500).
        """
        run = await run_preflight(
            transport,
            app=AppIdentity(app_name),
            budget=RunBudget(
                seconds=check_budget_seconds(preflight_input.timeout_seconds),
                started=time.monotonic(),
            ),
            tiers=tiers,
            credentials=RequestCredentials(credentials),
            build_input=lambda _resolved, handler_budget: _check_input(
                preflight_input, tiers, handler_budget
            ),
            # Already bound by the route: the handler sees this request's id
            # and the route's secret store, as every other route's handler does.
            bind_context=lambda _creds: nullcontext(context),
        )
        if isinstance(run, Verdict):
            return run.output
        raise run.exc

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    async def _probe_warmup(source: PreflightInput) -> WarmupObservation:
        """One ``warmup`` probe for the entry point, bounded by the app's probe
        timeout. A probe still running at the bound reads as ``WARMING``."""
        warmup_input = WarmupInput.model_validate(
            {
                **{
                    name: getattr(source, name)
                    for name in WarmupInput.model_fields
                    if name in PreflightInput.model_fields
                },
                "probe_timeout_seconds": _warmup_probe_timeout,
            }
        )
        # Both callers bound the request's context; the transport hands it to
        # a module hook.
        seen = await bounded_warmup_probe(
            transport.warmup(warmup_input), _warmup_probe_timeout
        )
        return seen or WarmupObservation(state=WarmupState.WARMING)

    def _log_http_crash(
        e: HTTPException, event: str, entrypoint: str, request_id: str
    ) -> None:
        """A ``crashed`` row for a 5xx ``HTTPException``, as ``/check`` writes.

        A 4xx is the response working as designed and writes no row.
        """
        if e.status_code >= 500:
            _log_route_outcome(
                event,
                app_name=app_name,
                entrypoint=entrypoint,
                request_id=request_id,
                outcome=PreflightRowOutcome.CRASHED.value,
                failure=None,
                reason=type(e).__name__,
                level="error",
            )

    @app.post("/workflows/v1/auth")
    async def test_auth(request: Request) -> JSONResponse:
        body = _normalize(lift_agent_json(await read_json_object(request)))
        auth_input = validate_request(AuthInput, body)
        credentials = [
            HandlerCredential(key=c.key, value=c.value) for c in auth_input.credentials
        ]
        context = _create_context(credentials)
        with bind_handler_context(context):
            try:
                return await _test_auth(auth_input, context)
            except HTTPException as e:
                _log_http_crash(
                    e, AUTH_TEST_EVENT, auth_input.entrypoint, context.request_id_str
                )
                raise
            except Exception as e:  # noqa: BLE001 — _route_failure_response logs it and answers the failure envelope
                return _route_failure_response(
                    e,
                    "Auth test",
                    app_name,
                    context.request_id_str,
                    component="auth_handler",
                    event=AUTH_TEST_EVENT,
                    entrypoint=auth_input.entrypoint,
                )

    async def _test_auth(
        auth_input: AuthInput, context: HandlerContext
    ) -> JSONResponse:
        logger.info(
            "Auth test started: app=%s request=%s",
            app_name,
            context.request_id_str,
        )
        # Per-entrypoint dispatch: multi-entrypoint apps may ship
        # `app.<segment>.handler.test_auth`. The orchestrator sends the
        # exact entry-point name (resolved from the marketplace catalog),
        # so this is a direct lookup — when it maps to a per-entrypoint
        # module, route to it; else (empty/single-entrypoint) fall through
        # to the app-level `Handler` instance. The SDR activity resolves
        # through the same helper.
        entrypoint = _validated_entrypoint(auth_input.entrypoint)
        run_test_auth = resolve_handler_op(
            handler, "test_auth", entrypoint, app_package=app_package
        )
        result = await run_test_auth(auth_input, context)
        logger.info(
            "Auth test completed: app=%s request=%s status=%s",
            app_name,
            context.request_id_str,
            result.status.value,
        )
        _log_route_outcome(
            AUTH_TEST_EVENT,
            app_name=app_name,
            entrypoint=entrypoint,
            request_id=context.request_id_str,
            outcome=result.status.value,
            failure=None if result.status.is_success else result.error,
        )
        data = result.model_dump(mode="json", exclude={"error": {"cause_repr"}})
        data["message"] = redact_secrets(data["message"])
        if data.get("error") is not None:
            data["error"] = _redacted_error(data["error"])
        return JSONResponse(
            status_code=result.status.http_status,
            content=_wrap_response(
                data,
                message=redact_secrets(
                    result.message or f"Authentication {result.status.value}"
                ),
                success=result.status.is_success,
            ),
        )

    # ------------------------------------------------------------------
    # Preflight
    # ------------------------------------------------------------------

    @app.post("/workflows/v1/check")
    async def preflight_check(request: Request) -> JSONResponse:
        body = _normalize_preflight_request(
            await read_json_object(request), normalize=_normalize
        )
        preflight_input = validate_request(PreflightInput, body)
        credentials = [
            HandlerCredential(key=c.key, value=c.value)
            for c in preflight_input.credentials
        ]
        context = _create_context(credentials)
        with bind_handler_context(context):

            def _crash_row(e: BaseException) -> None:
                observer.crash(
                    e, entrypoint=entrypoint, request_id=context.request_id_str
                )

            # Seeded from the *requested* value, not "", so a raise before
            # validation still names what the caller asked for — an empty
            # seed would be stamped as "<implicit>" and misattribute the row.
            entrypoint = preflight_input.entrypoint or ""
            try:
                logger.info(
                    "Preflight check started: app=%s request=%s",
                    app_name,
                    context.request_id_str,
                )
                # Per-entrypoint dispatch (see test_auth above for rationale).
                entrypoint = _validated_entrypoint(preflight_input.entrypoint)
                # Without ``tiers`` the request is today's: every tier, no
                # warmup probe. ``tiers`` naming WARMUP probes the warmup first
                # (the caller asked for compute); ``tiers`` without it never
                # starts compute (the design's cost policy).
                requested = preflight_input.tiers
                tiered = "tiers" in preflight_input.model_fields_set
                observation: WarmupObservation | None = None
                run_tiers = requested
                if tiered and CheckTier.WARMUP in requested:
                    observation = await _probe_warmup(preflight_input)
                    if observation.state is not WarmupState.READY:
                        run_tiers = requested - {CheckTier.WARMUP}
                if run_tiers:
                    result = await _run_checks(
                        preflight_input, run_tiers, credentials, context
                    )
                else:
                    result = PreflightOutput(status=PreflightStatus.READY)
                if tiered:
                    result = _with_warmup_verdict(
                        result,
                        observation,
                        app_name,
                        warmup_pending=CheckTier.WARMUP not in run_tiers
                        and (
                            observation is not None
                            or has_warmup(handler, entrypoint, app_package)
                        ),
                    )
                observer.outcome(
                    result, entrypoint=entrypoint, request_id=context.request_id_str
                )
                return JSONResponse(content=_preflight_response(result))
            except HTTPException as e:
                # Deliberate client-facing responses (e.g. 400 from a malformed
                # entrypoint name) pass through unrecorded — the response *is*
                # the channel, so a row would double-count what the caller can
                # already see. A 5xx raised this way is a crash wearing an HTTP
                # status: it reaches none of the boundary handlers around it, so
                # without this it drops out of the setup funnel's denominator —
                # the same hole on this surface that CONNECT-1170 gap 3 closed
                # for handler raises.
                if e.status_code >= 500:
                    _crash_row(e)
                raise
            except Exception as e:  # noqa: BLE001 — _route_failure logs it and the route answers with a failure response
                status = _route_failure(
                    e, "Preflight check", app_name, context.request_id_str
                )
                _crash_row(e)
                if isinstance(e, AppError):
                    return _preflight_failure_response(e, app_name, status)
                # No ``cause``: this error only types the body, which never
                # renders one; the raise is logged and recorded above.
                return _preflight_failure_response(
                    InternalError(
                        message="Preflight could not be verified due to an internal error.",
                        app_name=app_name,
                        retryable=False,
                        component="preflight_handler",
                        classification_pending=True,
                    ),
                    app_name,
                    status,
                    "Internal server error",
                )

    # ------------------------------------------------------------------
    # Warmup
    # ------------------------------------------------------------------

    @app.post("/workflows/v1/warmup")
    async def warmup(request: Request) -> JSONResponse:
        """Probe the source's compute once and report what it saw.

        Stateless and idempotent: the UI polls it, sending ``/check``'s body
        each time, until ``state`` is ``ready``, then calls ``/check`` with
        ``tiers=["warmup"]``. No request is held longer than one probe timeout.
        ``ceiling_seconds`` is the app's warmup ceiling, so the UI has a stop
        condition of its own.
        """
        body = _normalize_preflight_request(
            await read_json_object(request), normalize=_normalize
        )
        preflight_input = validate_request(PreflightInput, body)
        credentials = [
            HandlerCredential(key=c.key, value=c.value)
            for c in preflight_input.credentials
        ]
        context = _create_context(credentials)
        with (
            bind_handler_context(context),
            _http_error_boundary(
                "Warmup",
                app_name,
                context.request_id_str,
                honor_handler_error_status=False,
            ),
        ):
            entrypoint = _validated_entrypoint(preflight_input.entrypoint)
            observation = await _probe_warmup(
                preflight_input.model_copy(update={"entrypoint": entrypoint})
            )
            logger.info(
                "Warmup probed: app=%s request=%s state=%s",
                app_name,
                context.request_id_str,
                observation.state.value,
            )
            return JSONResponse(
                content=_wrap_response(
                    {
                        **_warmup_body(observation),
                        "ceiling_seconds": _warmup_ceiling,
                    },
                    message=f"Warmup {observation.state.value}",
                    success=observation.state is not WarmupState.UNAVAILABLE,
                ),
            )

    # ------------------------------------------------------------------
    # Metadata
    # ------------------------------------------------------------------

    @app.post("/workflows/v1/metadata")
    async def fetch_metadata(request: Request) -> JSONResponse:
        body = _normalize(lift_agent_json(await read_json_object(request)))
        metadata_input = validate_request(MetadataInput, body)
        metadata_input = mirror_template_key(metadata_input)
        credentials = [
            HandlerCredential(key=c.key, value=c.value)
            for c in metadata_input.credentials
        ]
        context = _create_context(credentials)
        with bind_handler_context(context):
            try:
                return await _fetch_metadata(metadata_input, context)
            except HTTPException as e:
                _log_http_crash(
                    e,
                    METADATA_FETCH_EVENT,
                    metadata_input.entrypoint,
                    context.request_id_str,
                )
                raise
            except Exception as e:  # noqa: BLE001 — _route_failure_response logs it and answers the failure envelope
                return _route_failure_response(
                    e,
                    "Metadata fetch",
                    app_name,
                    context.request_id_str,
                    component="metadata_handler",
                    event=METADATA_FETCH_EVENT,
                    entrypoint=metadata_input.entrypoint,
                )

    async def _fetch_metadata(
        metadata_input: MetadataInput, context: HandlerContext
    ) -> JSONResponse:
        logger.info(
            "Metadata fetch started: app=%s request=%s",
            app_name,
            context.request_id_str,
        )
        # Per-entrypoint dispatch (see test_auth above for rationale).
        entrypoint = _validated_entrypoint(metadata_input.entrypoint)
        run_fetch_metadata = resolve_handler_op(
            handler, "fetch_metadata", entrypoint, app_package=app_package
        )
        result = await run_fetch_metadata(metadata_input, context)

        # Both SqlMetadataOutput and ApiMetadataOutput expose
        # .objects — model_dump() produces the correct shape for
        # the corresponding frontend widget (sqltree / apitree).
        data = [
            obj.model_dump() if hasattr(obj, "model_dump") else obj
            for obj in result.objects
        ]
        count = len(result.objects)
        logger.info(
            "Metadata fetch completed: app=%s request=%s type=%s objects=%d",
            app_name,
            context.request_id_str,
            type(result).__name__,
            count,
        )
        _log_route_outcome(
            METADATA_FETCH_EVENT,
            app_name=app_name,
            entrypoint=entrypoint,
            request_id=context.request_id_str,
            outcome="success",
            failure=None,
        )
        # message omitted: a non-empty message field caused the
        # frontend filter widgets to render empty dropdowns
        return JSONResponse(content=_wrap_response(data))

    if include_app_routers:
        include_app_routers_on(app, handler, app_name)


def include_app_routers_on(app: FastAPI, handler: Handler, app_name: str) -> None:
    """Serve the routers ``handler.routers()`` returns, after the SDK's own routes.

    This is how an app adds endpoints of its own. The worker's handler service
    and the API host both come here, so an app route is served identically in
    both places, and the host needs no knowledge of it. A router that redefines
    a path and method the SDK already serves is refused at startup: it would
    otherwise be shadowed on one surface and not the other.
    """
    routers = list(handler.routers())
    if not routers:
        return
    taken = {
        (getattr(r, "path", ""), method)
        for r in app.routes
        for method in (getattr(r, "methods", None) or ())
    }
    for router in routers:
        for route in router.routes:
            # ``route.path`` already carries the router's prefix (APIRouter
            # applies it when the route is added), and the router is included
            # with no extra prefix, so it is exactly the path that will be served.
            path = getattr(route, "path", "")
            for method in getattr(route, "methods", None) or ():
                if (path, method) in taken:
                    raise ValueError(
                        f"{app_name}: handler router redefines {method} {path}, "
                        "which the SDK already serves"
                    )
        app.include_router(router)
