"""FastAPI service for per-app handler operations.

This module provides the FastAPI application that serves handler
operations for a single app. Each app runs its own handler service.

Routes:
    POST /workflows/v1/auth - Test authentication
    POST /workflows/v1/check - Run preflight checks (optionally only some ``tiers``)
    POST /workflows/v1/warmup - Probe the source's compute once (stateless)
    POST /workflows/v1/metadata - Fetch metadata
    POST /workflows/v1/start - Start workflow execution (only with
        ``serve_workflow_start=True``: combined mode, never handler mode)
    POST /workflows/v1/stop/{workflow_id}/{run_id:path} - Stop workflow
    GET  /workflows/v1/result/{workflow_id} - Get workflow result
    GET  /workflows/v1/status/{workflow_id}/{run_id:path} - Get workflow status
    GET  /workflows/v1/config/{config_id} - Get workflow config
    POST /workflows/v1/config/{config_id} - Update workflow config
    POST /workflows/v1/file - Upload file to object storage
    GET  /health - Health check (k8s liveness probe)
    GET  /server/ready - Readiness probe (the co-hosted worker's readiness in combined mode)
    GET  /metrics - Prometheus metrics endpoint (when enabled)
    GET  / - Serve frontend UI (app/generated/frontend/static/index.html)

Usage::

    handler = MyHandler()
    app = create_app_handler_service(handler, app_name="my-app")
    uvicorn.run(app, host="0.0.0.0", port=8000)
"""

from __future__ import annotations

import dataclasses
import inspect
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import msgspec
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel as PydanticBaseModel

from application_sdk import _deprecation
from application_sdk._env import SDR_HANDLER_ROUTES_ENV
from application_sdk._env import dev_local_vault_enabled as _dev_local_vault_enabled
from application_sdk._runtime.offload import (  # also re-exported (served here before object_routes)
    run_in_thread,
)
from application_sdk.app.entrypoint import (
    entrypoint_module_segment,
)
from application_sdk.app.registry import AppNotRegisteredError, AppRegistry
from application_sdk.common._generated_tree import (  # noqa: F401 — MANIFEST_STEM, choose_form_configmap, names_entrypoint re-exported (served here before metadata_routes)
    MANIFEST_STEM,
    choose_form_configmap,
    eligible_form_configmaps,
    form_entrypoints,
    names_entrypoint,
)
from application_sdk.common.build_identity import (  # noqa: F401 — re-exported (served here before metadata_routes)
    BUILD_ID_ENV,
    BUILD_IDENTITY_CONFIGMAP_ID,
    build_identity,
)
from application_sdk.common.dispatch import (  # noqa: F401 — re-exported (served here before workflow_routes)
    canonical_workflow_type,
    resolve_dispatch_workflow_id,
)
from application_sdk.common.task_queue import (  # noqa: F401 — resolve_manifest_tokens re-exported (served here before metadata_routes)
    resolve_manifest_tokens,
    task_queue_from_env,
)
from application_sdk.constants import CONTRACT_GENERATED_DIR as _CONTRACT_GENERATED_DIR
from application_sdk.constants import DEPLOYMENT_NAME, LOCAL_ENVIRONMENT
from application_sdk.errors import PreconditionError
from application_sdk.handler.base import Handler
from application_sdk.handler.context import HandlerContext
from application_sdk.handler.contracts import (  # noqa: F401 — FileUploadResponse re-exported (served here before object_routes)
    EventTriggerConfig,
    FileUploadResponse,
    SubscriptionConfig,
)
from application_sdk.handler.manifest import AppManifest
from application_sdk.handler.service_errors import (  # noqa: F401 — re-exported for existing importers (raised in object_routes)
    InvalidConfigIdError,
    InvalidConfigTypeError,
    TempPathEscapeError,
)
from application_sdk.observability import metrics as _metrics_module
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage._observability_sink import (
    install_observability_store_sink,
)
from application_sdk.storage.errors import StorageNotFoundError
from application_sdk.storage.ops import normalize_key

__all__ = [
    "CONTRACT_GENERATED_DIR",
    "create_app_handler_service",
    "generated_entrypoints",
    "HandlerFn",
    "run_app_handler_service",
    "SAGE_V2_WIDGET",
    "sagev2_warmup_flag",
    "warn_on_warmup_flag_drift",
    "WorkflowClientConfig",
]


logger = get_logger(__name__)

# Names this module imported (and so offered) before its handler routes moved to
# the api package; kept importable from here, same objects.
from application_sdk.credentials.ingress import lift_agent_json  # noqa: E402,F401
from application_sdk.errors import FailureCategory  # noqa: E402,F401
from application_sdk.errors.base import (  # noqa: E402,F401
    AppError,
    safe_traceback,
    sanitize_cause_repr,
)
from application_sdk.errors.leaves import InternalError  # noqa: E402,F401
from application_sdk.handler._dispatch import (  # noqa: E402
    audit_entrypoint_hooks,
)
from application_sdk.handler._preflight_outcome import (  # noqa: E402
    PreflightSurface,
    emit_preflight_check_outcome,
    emit_preflight_crash_outcome,
)
from application_sdk.handler._warmup import (  # noqa: E402,F401 — re-exported for existing importers
    bounded_warmup_probe,
    rows_outside_tiers,
    warmup_ceiling_seconds,
    warmup_probe_timeout_seconds,
    warmup_unavailable_error,
)
from application_sdk.handler.base import HandlerError  # noqa: E402,F401
from application_sdk.handler.context import bind_handler_context  # noqa: E402,F401

# The handler HTTP surface lives in the api package and is shared with the
# consolidated API host. These private names are the same objects, kept for the
# worker-only routes below (and tests) that use them.
from application_sdk.handler.contracts import (  # noqa: E402
    _CREDENTIAL_KEYS as _SDK_CREDENTIAL_KEYS,
)
from application_sdk.handler.contracts import (  # noqa: E402,F401 — re-exported for existing importers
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
    unverifiable_preflight_result,
)
from application_sdk.handler.contracts import (  # noqa: E402,F401 — re-exported
    flatten_credentials_to_pairs as _flatten_to_pairs,
)
from application_sdk.handler.contracts import (  # noqa: E402
    normalize_credentials as _contracts_normalize_credentials,
)
from application_sdk.handler.request_contract import ModelT  # noqa: E402,F401
from application_sdk.handler.request_contract import (  # noqa: E402,F401 — re-exported
    RequestContractError as _RequestContractError,
)
from application_sdk.handler.request_contract import (  # noqa: E402 — re-exported
    read_json_object as _read_json_object,
)
from application_sdk.handler.request_contract import (  # noqa: E402,F401 — re-exported
    validate_request as _validate_request,
)
from application_sdk.handler.routes import (  # noqa: E402,F401 — re-exported for existing importers
    _CATEGORY_TO_HTTP,
    _app_error_to_http_status,
    _import_optional_app_module,
    _normalize_preflight_request,
    _preflight_failure_response,
    _preflight_response,
    _preflight_runtime_summary,
    _summarize_check,
    _validated_entrypoint,
    _wrap_response,
    has_warmup,
    include_app_routers_on,
    register_handler_routes,
)

_RequestNormalizer = Callable[[dict[str, Any]], dict[str, Any]]
"""Turns a raw request body into the shape the handler inputs validate."""

#: The app's credential-form keys while a legacy ``_normalize_credentials``
#: wrapper runs. The wrapper takes only the body, so this is how the original
#: it calls learns them.
_form_credential_keys: ContextVar[frozenset[str]] = ContextVar(
    "_form_credential_keys", default=frozenset()
)


def _sdk_normalize_credentials(body: dict[str, Any]) -> dict[str, Any]:
    """The SDK's credential normalization, as ``service._normalize_credentials`` served it.

    Honours a rebound ``service._CREDENTIAL_KEYS`` and the app's credential-form
    keys, so an app that wraps this function keeps both until v4.0.0.
    """
    rebound_keys = globals().get("_CREDENTIAL_KEYS")
    keys = _SDK_CREDENTIAL_KEYS if rebound_keys is None else frozenset(rebound_keys)
    return _contracts_normalize_credentials(
        body, keys=keys, extra_keys=_form_credential_keys.get()
    )


_LEGACY_NORMALIZATION_GLOBALS: dict[str, object] = {
    "_CREDENTIAL_KEYS": _SDK_CREDENTIAL_KEYS,
    "_normalize_credentials": _sdk_normalize_credentials,
}

#: Connector apps used to extend the worker's credential normalization by
#: rebinding these module globals at import time. The SDK now reads the extra
#: credential keys from the app's generated credential forms, on the worker and
#: the API host alike; a rebind here only ever reached the worker. Literal per
#: entry: the surface gate and gen-deprecations read this table statically.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "_CREDENTIAL_KEYS": (
        "the app's generated credential form (contract/app.pkl)",
        "every top-level field the form declares is now a credential key on "
        "every surface, so drop the rebind",
    ),
    "_normalize_credentials": (
        "a field the entry point's input contract declares",
        "send the field the input reads; a legacy request shape the contract "
        "cannot express is a gap to raise with the SDK, not a request to rewrite",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=_LEGACY_NORMALIZATION_GLOBALS.__getitem__,
)

_warned_legacy_rebinds: set[str] = set()


def _legacy_rebinds() -> dict[str, object]:
    """The deprecated normalization globals an app has rebound on this module."""
    module_globals = globals()
    # Binding back the value the shim served (a test restoring what it read)
    # is not a rebind.
    return {
        name: module_globals[name]
        for name, default in _LEGACY_NORMALIZATION_GLOBALS.items()
        if name in module_globals and module_globals[name] is not default
    }


def _worker_request_normalizer(
    generated_dir: Callable[[], Path | None],
) -> _RequestNormalizer:
    """The worker's request normalization: the API host's, or a legacy rebind's.

    Built once per service. Without a rebind it is exactly the API host's
    (:func:`~application_sdk.handler.metadata_routes._credential_normalizer`).
    An app that still rebinds ``service._CREDENTIAL_KEYS`` or
    ``service._normalize_credentials`` keeps that behaviour on the worker until
    v4.0.0, with a logged warning, and keeps its credential-form keys too.
    """
    normalize = _credential_normalizer(generated_dir)

    def worker_normalize(body: dict[str, Any]) -> dict[str, Any]:
        rebound = _legacy_rebinds()
        if not rebound:
            return normalize(body)
        for name in rebound.keys() - _warned_legacy_rebinds:
            _warned_legacy_rebinds.add(name)
            logger.warning(
                "An app rebinds application_sdk.handler.service.%s, which is "
                "deprecated and honoured on the worker only until v4.0.0; use "
                "%s instead",
                name,
                _DEPRECATED_CONSTANTS[name][0],
            )
        form_keys = _credential_form_keys_of(generated_dir())
        # Whatever the app bound: a body -> body callable, a set of key names.
        rebound_fn = cast(
            "_RequestNormalizer | None", rebound.get("_normalize_credentials")
        )
        if rebound_fn is not None:
            token = _form_credential_keys.set(form_keys)
            try:
                return rebound_fn(body)
            finally:
                _form_credential_keys.reset(token)
        rebound_keys = cast("frozenset[str] | None", rebound.get("_CREDENTIAL_KEYS"))
        keys = _SDK_CREDENTIAL_KEYS if rebound_keys is None else rebound_keys
        return _contracts_normalize_credentials(body, keys=keys, extra_keys=form_keys)

    return worker_normalize


class _GatePreflightObserver:
    """Reports ``/check`` verdicts and crashes through the preflight gate's emitters.

    The shared route takes an observer so the API host (no gate) can log instead;
    the worker keeps the setup funnel's outcome rows exactly as before.
    """

    def __init__(self, app_name: str) -> None:
        self._app_name = app_name

    def outcome(
        self, result: PreflightOutput, *, entrypoint: str, request_id: str
    ) -> None:
        emit_preflight_check_outcome(
            logger,
            self._app_name,
            result,
            surface=PreflightSurface.HTTP,
            entrypoint=entrypoint,
            request_id=request_id,
        )

    def crash(self, exc: BaseException, *, entrypoint: str, request_id: str) -> None:
        emit_preflight_crash_outcome(
            logger,
            self._app_name,
            exc,
            surface=PreflightSurface.HTTP,
            entrypoint=entrypoint,
            request_id=request_id,
        )


def _record_proxy_failure(
    reason: str,
    log_message: str,
    *log_args: object,
    exc_info: bool = False,
) -> None:
    """Record a Temporal-core ``/metrics`` proxy failure.

    Increments the ``temporal_core_metrics_proxy_failures_total`` counter
    so failures are observable from VictoriaMetrics (and not just buried
    in the logs), and emits a bounded diagnostic. ``reason`` should be a
    bounded label value — exception class name, ``http_<status>`` or
    ``oversize``."""
    counter = _metrics_module.create_counter(
        "temporal_core_metrics_proxy_failures",
        description=(
            "Failures fetching the Temporal Rust-core /metrics endpoint via "
            "the in-process FastAPI proxy. Each increment is one scrape "
            "where Temporal-core series were not retrievable."
        ),
        unit="1",
    )
    counter.add(1, {"reason": reason})
    logger.warning(log_message, *log_args, exc_info=exc_info)


if TYPE_CHECKING:
    from obstore.store import ObjectStore
    from temporalio.client import Client
    from temporalio.converter import DataConverter

    from application_sdk.app.base import App
    from application_sdk.app.entrypoint import EntryPointMetadata
    from application_sdk.infrastructure.secrets import SecretStore
    from application_sdk.server.health import WorkerHealthServer


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Workflow client config and singleton
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class WorkflowClientConfig:
    """Configuration for the Temporal client used by the /start endpoint."""

    host: str = ""
    namespace: str = "default"
    task_queue: str = ""
    app_name: str = ""
    app_class: type[App] | None = dataclasses.field(default=None, repr=False)
    data_converter: DataConverter | None = dataclasses.field(default=None, repr=False)

    # TLS
    tls_enabled: bool = False
    tls_server_root_ca_cert_path: str = ""
    tls_client_cert_path: str = ""
    tls_client_private_key_path: str = ""
    tls_domain: str = ""

    # Auth
    auth_enabled: bool = False
    auth_client_id: str = ""
    auth_client_secret: str = ""
    auth_token_url: str = ""
    auth_base_url: str = ""
    auth_scopes: str = ""

    # Temporal Rust-core metrics
    enable_temporal_core_metrics: bool = True
    prometheus_bind_address: str = ""

    # Workflow execution timeout
    workflow_max_timeout_hours: int | None = None

    def is_configured(self) -> bool:
        return bool(self.host and self.app_class and self.app_name)


@dataclasses.dataclass
class _HandlerServiceState:
    """One handler service's configuration, stores and Temporal client.

    :func:`create_app_handler_service` builds one per FastAPI app and keeps it
    on ``app.state`` (:data:`_SERVICE_STATE_ATTR`); every route closes over
    its own, so two services built in one process (tests, the dev runner, a
    shared API host) never read each other's config, store or namespace.
    """

    workflow_config: WorkflowClientConfig
    secret_store: SecretStore | None = dataclasses.field(default=None, repr=False)
    storage: ObjectStore | None = dataclasses.field(default=None, repr=False)
    # Built on the first workflow route, never at startup: a handler must boot
    # and serve its non-workflow routes with Temporal unreachable.
    temporal_client: Client | None = dataclasses.field(default=None, repr=False)
    # Held for the client's lifetime: it owns the token-refresh task.
    auth_manager: Any | None = dataclasses.field(default=None, repr=False)


#: The ``app.state`` attribute holding the service's :class:`_HandlerServiceState`.
_SERVICE_STATE_ATTR = "handler_service"


async def _close_service_state(state: _HandlerServiceState) -> None:
    """Release what *state* built lazily: stop its token-refresh task and drop
    its Temporal client, so a service that stops while the process runs on
    leaves no task behind. A later workflow route connects again."""
    auth_manager = state.auth_manager
    state.auth_manager = None
    state.temporal_client = None
    if auth_manager is not None:
        await auth_manager.shutdown()


async def _run_event_handlers(handlers: list[Callable[[], Any]]) -> None:
    """Run FastAPI ``startup`` / ``shutdown`` event handlers in order, as its
    default lifespan does: a sync handler is called, an async one awaited."""
    for handler in handlers:
        result = handler()
        if inspect.isawaitable(result):
            await result


def _service_lifespan(
    state: _HandlerServiceState,
    mcp_lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """The handler service's lifespan over *state*.

    Supplying a lifespan replaces FastAPI's default one, which is what runs
    the app's ``on_startup`` / ``on_shutdown`` handlers (registered through
    ``app.router.add_event_handler``, or copied from an app router by
    ``include_router``), so this runs them itself, as the default does.
    Routers' own lifespans are merged in by FastAPI. The service also owns its
    Temporal client and token-refresh task, so it stops them when it stops: a
    process that serves several apps, or removes one, must not keep a
    refresher running per removed service.

    Every teardown step is pushed on one exit stack as soon as its setup has
    run, so each one runs, in reverse order, even when an earlier one raises.
    """

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            stack.push_async_callback(_close_service_state, state)
            await _run_event_handlers(fastapi_app.router.on_startup)
            stack.push_async_callback(
                _run_event_handlers, fastapi_app.router.on_shutdown
            )
            if mcp_lifespan is not None:
                await stack.enter_async_context(mcp_lifespan(fastapi_app))
            yield

    return lifespan


def _service_state(app: FastAPI) -> _HandlerServiceState:
    """The :class:`_HandlerServiceState` of an app built by :func:`create_app_handler_service`."""
    return cast("_HandlerServiceState", getattr(app.state, _SERVICE_STATE_ATTR))


# Directory where generated contract JSON files are stored
CONTRACT_GENERATED_DIR = Path(_CONTRACT_GENERATED_DIR)


def _entrypoint_form(entrypoint: str) -> tuple[Path | None, list[Path]]:
    """The generated setup form served for *entrypoint* (see
    :func:`application_sdk.handler.metadata_routes.entrypoint_form`)."""
    return entrypoint_form(CONTRACT_GENERATED_DIR, entrypoint)


def generated_entrypoints() -> list[str]:
    """The entry points the generated tree serves a setup form for.

    Each subdirectory of ``CONTRACT_GENERATED_DIR`` holding an eligible form is
    one entry point (the multi-entry-point layout). With none, a flat form makes
    the app's single entry point, reported as ``""`` (the app-level handler).
    Read from disk so the handler process never imports the app registry.
    """
    return form_entrypoints(CONTRACT_GENERATED_DIR)


SAGE_V2_WIDGET = "sageV2"
"""The ``ui.widget`` value of the setup form's preflight widget."""


def sagev2_warmup_flag(form: dict[str, Any]) -> bool | None:
    """What a generated setup form declares about the app's warmup.

    Reads the top-level ``config.properties`` (the walk the setup UI makes to
    find its preflight widget) for a property whose ``ui.widget`` is
    ``sageV2``. ``None`` when there is none; otherwise whether any such widget
    sets ``ui.warmup`` to ``true``. A missing ``ui.warmup`` is ``false``.
    """
    config = form.get("config", form)
    properties = config.get("properties") if isinstance(config, dict) else None
    if not isinstance(properties, dict):
        return None
    flags = [
        prop["ui"].get("warmup") is True
        for prop in properties.values()
        if isinstance(prop, dict)
        and isinstance(prop.get("ui"), dict)
        and prop["ui"].get("widget") == SAGE_V2_WIDGET
    ]
    return any(flags) if flags else None


def warn_on_warmup_flag_drift(
    entrypoints: list[str], has_warmup: Callable[[str], bool]
) -> list[str]:
    """Log a WARNING for each entry point whose setup form and handler disagree
    about the warmup. Returns the entry points it warned about.

    The form's SageV2 ``ui.warmup`` flag tells the setup UI to run the warmup
    flow; *has_warmup* says whether the entry point's handler actually has one
    (a module ``warmup`` hook, or an app handler overriding
    ``Handler.warmup``). The contract is the source of the flag, so nothing is
    changed here: a mismatch is only reported. An entry point with no served
    form, or a form with no SageV2 widget, has nothing to compare.
    """
    drifted: list[str] = []
    for entrypoint in entrypoints:
        target, _ = _entrypoint_form(entrypoint)
        if target is None:
            continue
        with open(target, encoding="utf-8") as f:
            form = msgspec.json.decode(f.read())
        declared = sagev2_warmup_flag(form) if isinstance(form, dict) else None
        if declared is None:
            continue
        actual = has_warmup(entrypoint)
        if declared == actual:
            continue
        drifted.append(entrypoint)
        if actual:
            logger.warning(
                "Entry point %s has a warmup (Handler.warmup is overridden or a "
                "module warmup hook exists) but its setup form %s does not set "
                "warmup on the SageV2 widget: the setup check will never run "
                "the warmup-tier checks, so missing grants on them surface "
                "only on a real run. Set warmup: true on the SageV2 widget in "
                "the app's contract.",
                entrypoint or "<app>",
                target.name,
            )
        else:
            logger.warning(
                "Entry point %s sets warmup on the SageV2 widget of its setup "
                "form %s but has no warmup (Handler.warmup is not overridden "
                "and there is no module warmup hook): the setup UI makes a "
                "/warmup round trip that always answers ready. Remove warmup "
                "from the SageV2 widget, or implement Handler.warmup.",
                entrypoint or "<app>",
                target.name,
            )
    return drifted


# The form-discovery exclusion vocabulary lives in
# `application_sdk.common._generated_tree`, which is the authority: this endpoint is
# what a tenant's /api/service/configmaps/<name> proxies to, and the FND-1667
# route check compares what this serves against the app's committed contract.
# A second copy of "which sibling JSON is a form" would let the server serve one
# file while the check compared against another — and that mismatch would read
# as a contract regression rather than as two divergent exclusion lists.
# `list_configmaps` below still uses its own `manifest`-only exclusion (a
# separate, deliberate decision).


# ``decode_fe_inputs`` has no caller here; it stays imported so the name remains
# importable from this module.
from application_sdk.handler.event_routes import (  # noqa: E402
    EventRoutesSource,
    register_event_routes,
)
from application_sdk.handler.metadata_routes import (  # noqa: E402,F401
    MAX_FE_INPUTS_BYTES,
    MetadataSource,
    _credential_form_keys_of,
    _credential_normalizer,
    decode_fe_inputs,
    entrypoint_form,
    handler_compute_manifest,
    register_metadata_routes,
)
from application_sdk.handler.object_routes import (  # noqa: E402
    ObjectRoutesSource,
    _store_failure,
    register_object_routes,
    validated_temp_path,
)

# Allowlist regex for entrypoint names: letter-start, then letters/digits/hyphens/underscores.
# Identical to the @entrypoint decorator constraint. Used as a path-traversal guard
# in get_manifest() before any filesystem path is constructed.
from application_sdk.handler.routes import _ENTRYPOINT_NAME_RE  # noqa: E402
from application_sdk.handler.workflow_routes import (  # noqa: E402
    WorkflowRoutesSource,
    _resolve_app_entrypoint,
    register_workflow_routes,
)

# Per-entry-point hook signatures resolved by the discovery helpers below.
# ``HandlerFn`` is the per-entry-point handler convention
# (``app.<segment>.handler.{test_auth,preflight_check,fetch_metadata,warmup}``); the
# input/output stay ``Any`` because the concrete contract pair is selected by
# ``fn_name`` at call time. ``_ComputeManifestFn`` is the dynamic-manifest hook
# (``app.<segment>.core.compute_manifest``) — it must be ``async def`` (the hook
# is prescriptively async-only; the call site simply ``await``s it). A sync
# ``def`` is not discovered and falls through to the static manifest (named by
# the startup audit, ``_dispatch.audit_entrypoint_hooks``).
# TODO(BLDX-1354): the connector-author hook surface is typed only as
# ``dict[str, Any]``; once the manifest / fe_inputs shapes stabilise, replace
# these with Pydantic models (e.g. ``Manifest`` / ``FeInputs``) so hook authors
# get validation + editor support instead of bare dicts.
HandlerFn = Callable[[Any, HandlerContext], Awaitable[Any]]
_ComputeManifestFn = Callable[
    [dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]
]


def _discover_compute_manifest(entrypoint: str) -> _ComputeManifestFn | None:
    """Look for a per-entrypoint ``compute_manifest`` hook.

    Convention: ``app.<segment>.core.compute_manifest`` where ``segment`` is
    :func:`~application_sdk.app.entrypoint.entrypoint_module_segment` of the
    entry-point name. Multi-entrypoint apps that need *dynamic* per-submission
    manifest substitution (placeholder fill-in, SQL generation, full DAG
    rewrite) drop a ``core.py`` next to their package's hand-written code with::

        async def compute_manifest(manifest: dict, fe_inputs: dict) -> dict: ...

    The hook must be ``async def`` — a sync ``def`` is not discovered and the
    route serves the static manifest unchanged. The static manifest (already
    token-substituted) is passed in; the coroutine's return value becomes the
    response body. Apps that don't define this module get the static manifest
    unchanged.

    Returns the callable or ``None`` if the module / attribute is absent or
    not a coroutine function. Best-effort discovery — never raises on import
    failure.

    Deprecated, removed in v4.0.0: the hook runs only on the worker, never on
    the consolidated API host, so use ``Handler.compute_manifest``. The notice
    is given once, at service start, by
    :func:`~application_sdk.handler._dispatch.audit_entrypoint_hooks`.
    """
    segment = entrypoint_module_segment(entrypoint)
    module = _import_optional_app_module(f"app.{segment}.core")
    if module is None:
        return None
    fn = getattr(module, "compute_manifest", None)
    # The hook is prescriptively async-only: the call site ``await``s it
    # directly, so require a coroutine function. A sync ``def`` (or any
    # non-callable) is not discovered and falls through to the static
    # manifest — mirroring ``_discover_handler_fn``. The startup audit WARNs.
    if fn is not None and not inspect.iscoroutinefunction(fn):
        logger.debug(
            "app.%s.core.compute_manifest found but not async; falling through to static manifest",
            segment,
        )
    return cast(
        "_ComputeManifestFn | None", fn if inspect.iscoroutinefunction(fn) else None
    )


#: Max size of the decoded ``fe_inputs`` query payload, in UTF-8 bytes.
#
# ``fe_inputs`` rides in a GET query string (``/workflows/v1/manifest?...``),
# so it is bounded by the request-line caps of whatever proxy fronts the app
# (nginx ``large_client_header_buffers`` defaults to 8 KB; ALB allows ~16 KB).
# This app-side cap turns "payload too large" into a clear 413 instead of an
# opaque upstream truncation/414. 8 KB was chosen empirically from the largest
# connector form we ship (asset-export-advanced, ~65 fields): a fully-populated
# form is ~1.6 KB decoded and a heavy multi-select (lists of qualified names /
# GUIDs / tags) is ~5 KB — so 8 KB leaves headroom without rejecting legitimate
# forms. Anything materially larger should move to a POST body (tracked
# follow-up) rather than grow the query string.
_MAX_FE_INPUTS_BYTES = MAX_FE_INPUTS_BYTES


# Allowed characters for config_id and config_type path components: one
# pattern, defined (and enforced by ``config_key``) in ``object_routes``; the
# worker's old private names are kept for existing importers.
from application_sdk.handler.object_routes import (  # noqa: E402,F401
    _CONFIG_KEY_RE,
    config_key,
)
from application_sdk.handler.object_routes import (  # noqa: E402,F401
    CONFIG_KEY_PATTERN as _CONFIG_KEY_PATTERN,
)

#: The one temp-path guard, shared with the host's routes; the old name is kept
#: for existing importers.
_validated_temp_path = validated_temp_path


async def _get_temporal_client(state: _HandlerServiceState) -> Client:
    """Get or lazily create *state*'s Temporal client.

    Connects through the same helper the worker uses, so the handler's
    ``/workflows`` routes and the worker cannot disagree on TLS, auth or
    token refresh. The client is cached on *state*, so it lives and dies with
    the service that built it.
    """
    if state.temporal_client is not None:
        return state.temporal_client

    # The handler's one remaining edge into worker code, and the same temporary
    # allowance as ``temporalio.client``: only the /workflows routes reach it,
    # and it goes with them in the shared-server migration (docs/concepts/handlers.md).
    from application_sdk.execution._temporal.auth import (  # noqa: PLC0415 — circular + import boundary: see docs/concepts/handlers.md, "The Handler Never Imports Worker Code"
        TemporalAuthConfig,
        TemporalConnectionSettings,
        connect_temporal_with_auth,
    )

    cfg = state.workflow_config
    connection = await connect_temporal_with_auth(
        TemporalConnectionSettings(
            host=cfg.host,
            namespace=cfg.namespace,
            data_converter=cfg.data_converter,
            tls_enabled=cfg.tls_enabled,
            tls_server_root_ca_cert_path=cfg.tls_server_root_ca_cert_path,
            tls_client_cert_path=cfg.tls_client_cert_path,
            tls_client_private_key_path=cfg.tls_client_private_key_path,
            tls_domain=cfg.tls_domain,
            auth=TemporalAuthConfig(
                client_id=cfg.auth_client_id,
                client_secret=cfg.auth_client_secret,
                token_url=cfg.auth_token_url,
                base_url=cfg.auth_base_url,
                scopes=cfg.auth_scopes,
            )
            if cfg.auth_enabled
            else None,
            enable_prometheus=cfg.enable_temporal_core_metrics,
            prometheus_bind_address=cfg.prometheus_bind_address,
        )
    )
    state.auth_manager = connection.auth_manager
    state.temporal_client = connection.client
    return connection.client


def _published_input_contract(ep: EntryPointMetadata) -> type[PydanticBaseModel]:
    """Resolve the entry point's *published* input contract.

    Apps generated by the contract-toolkit ship a rich, declarative
    ``AppInputContract`` — every configured field plus ``CredentialRef``-typed
    credential fields — at ``app/generated/{entrypoint}/_input.py`` (or
    ``app/generated/_input.py`` for a single-entry-point app). That is distinct
    from the thin runtime wrapper the ``@entrypoint`` method accepts (which uses
    ``extra="allow"`` just to carry the AE config dict and hydration state), and
    it is the schema Heracles needs to validate caller inputs and discover
    credential fields by their ``CredentialRef``/``AgentCredentialSpec`` ``$ref``.

    Prefer that generated contract by convention; fall back to the entry point's
    runtime ``input_type`` when no generated contract module exists (so apps that
    don't use the contract-toolkit keep working unchanged). A generated module
    that exists but fails to import raises rather than falling back.
    """
    ep_module = ep.name.replace("-", "_")
    for module_path in (
        f"app.generated.{ep_module}._input",
        "app.generated._input",
    ):
        # Absent module → next candidate. A generated module that exists but
        # fails to import raises: serving the thin contract instead would hide
        # its CredentialRef fields from Heracles.
        module = _import_optional_app_module(module_path)
        if module is None:
            continue
        contract = getattr(module, "AppInputContract", None)
        if contract is not None and hasattr(contract, "model_json_schema"):
            logger.debug(
                "input-contract: using generated AppInputContract from %s for entrypoint %s",
                module_path,
                ep.name,
            )
            return contract
    logger.debug(
        "input-contract: no generated AppInputContract for entrypoint %s; "
        "falling back to runtime input_type %s",
        ep.name,
        getattr(ep.input_type, "__name__", ep.input_type),
    )
    return ep.input_type


def _marketplace_entrypoint_contract(
    entrypoint_name: str,
) -> type[PydanticBaseModel] | None:
    """Resolve a *marketplace* entry point's published input contract from disk.

    Bundle ("uber") apps expose marketplace entry points as generated contract
    directories — ``CONTRACT_GENERATED_DIR/<entrypoint>/manifest.json`` — whose
    DAGs are computed per submission by ``compute_manifest``. Those entry
    points are **not** ``@entrypoint`` workflow registrations (the registry
    holds the DAG-node workflows, e.g. ``<entrypoint>-post``), so registry
    resolution 404s on them and ``/v1/app`` creation breaks even though the
    manifest and configmap routes — which are filesystem-first — serve them
    fine. This gives the input-contract route the same filesystem authority.

    The contract toolkit emits each bundle entry point's ``AppInputContract``
    as ``app/generated/<entrypoint_snake>/_input.py``, which imports. An older
    toolkit wrote it under the kebab-named generated dir, which is not a Python
    package, so apps relocated it to ``app/<entrypoint_snake>/_input.py``.
    Check the generated path first (parity with ``_published_input_contract``),
    then that legacy relocation path.

    Returns ``None`` when the entry point has no generated contract dir or no
    ``AppInputContract`` module — callers fall back to their existing
    behavior. A contract module that exists but fails to import raises.
    """
    from application_sdk.app.entrypoint import (  # noqa: PLC0415 — circular at module import time
        entrypoint_module_segment,
    )

    # The route already validates the name, but this helper must be safe on
    # its own: the name reaches both a filesystem path and an import path.
    # The regex forbids path separators and dots; the containment check makes
    # the no-traversal property locally provable (py/path-injection).
    if not _ENTRYPOINT_NAME_RE.match(entrypoint_name):
        return None
    generated_root = os.path.realpath(CONTRACT_GENERATED_DIR)
    ep_manifest = os.path.realpath(
        os.path.join(generated_root, entrypoint_name, "manifest.json")
    )
    if not ep_manifest.startswith(generated_root + os.sep):
        return None
    if not os.path.isfile(ep_manifest):
        return None
    ep_module = entrypoint_module_segment(entrypoint_name)
    for module_path in (
        f"app.generated.{ep_module}._input",
        f"app.{ep_module}._input",
    ):
        # Absent module → next candidate. A generated module that exists but
        # fails to import raises: serving the thin contract instead would hide
        # its CredentialRef fields from Heracles.
        module = _import_optional_app_module(module_path)
        if module is None:
            continue
        contract = getattr(module, "AppInputContract", None)
        if contract is not None and hasattr(contract, "model_json_schema"):
            logger.debug(
                "input-contract: using marketplace AppInputContract from %s "
                "for entrypoint %s (filesystem-resolved bundle entry point)",
                module_path,
                entrypoint_name,
            )
            return contract
    return None


_WORKFLOW_SENSITIVE_FIELDS = {
    "username",
    "password",
    "extra",
    "url",
    "driverProperties",
    "sodaConnection",
}


def _config_objectstore_key(config_id: str, config_type: str = "workflows") -> str:
    """Build S3 key matching v2 SDK statestore path convention.

    Path: persistent-artifacts/apps/{app_name}/{type}/{id}/config.json — the
    worker's own app name over :func:`~application_sdk.handler.object_routes.config_key`.
    """
    from application_sdk.constants import (  # noqa: PLC0415 — cold path: only when computing app paths
        APPLICATION_NAME,
    )

    return config_key(APPLICATION_NAME, config_id, config_type)


def _read_json_file(path: str) -> dict[str, Any]:
    """Read and parse the JSON file at *path*; runs in a thread."""
    return msgspec.json.decode(Path(path).read_bytes())


def _read_frontend_html(frontend_assets_path: str) -> str | None:
    """The UI's ``index.html``, or ``None`` when the image ships none; runs in a thread."""
    index_html = Path(frontend_assets_path, "index.html")
    if not index_html.is_file():
        return None
    return index_html.read_text(encoding="utf-8")


async def _config_load_from_objectstore(
    storage: ObjectStore | None, config_id: str, config_type: str = "workflows"
) -> dict[str, Any] | None:
    """Load workflow config from object store (S3) fallback."""
    if storage is None:
        return None

    from application_sdk.storage.ops import download_file  # noqa: PLC0415

    key = _config_objectstore_key(config_id, config_type)
    # A private directory, removed whole: download_file stages through a
    # ``.sdk-partial/`` directory beside its destination, which a bare
    # mkstemp file would leave behind in the shared temp dir on every read.
    tmp_dir = _validated_temp_path(tempfile.mkdtemp())
    safe_tmp = os.path.join(tmp_dir, "config.json")

    try:
        await download_file(key, local_path=safe_tmp, store=storage)
        return await run_in_thread(_read_json_file, safe_tmp)
    except (StorageNotFoundError, FileNotFoundError):
        # A missing key is the ordinary 404. Any other failure propagates: the
        # route answers 503, since the store could not answer.
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def _config_save_to_objectstore(
    storage: ObjectStore | None,
    config_id: str,
    body: dict[str, Any],
    config_type: str = "workflows",
) -> bool:
    """Save workflow config to object store (S3) fallback."""
    if storage is None:
        return False

    from application_sdk.storage.ops import put_json  # noqa: PLC0415

    key = _config_objectstore_key(config_id, config_type)
    await put_json(key, body, store=storage)
    return True


async def _provision_local_vault(
    storage: ObjectStore | None, guid: str, body: dict[str, Any]
) -> JSONResponse:
    """Split credentials into sensitive/non-sensitive and persist locally.

    Sensitive fields are written to ``./local/dapr/secrets/secrets.json`` keyed by guid.
    Non-sensitive fields are written to object storage via the config endpoint.
    """
    if DEPLOYMENT_NAME != LOCAL_ENVIRONMENT:
        raise HTTPException(status_code=403, detail="Dev-only endpoint")

    sensitive: dict[str, Any] = {}
    non_sensitive: dict[str, Any] = {}
    for key, value in body.items():
        if key in _WORKFLOW_SENSITIVE_FIELDS:
            sensitive[key] = value
        else:
            non_sensitive[key] = value

    # Write sensitive fields to the local secrets file.
    # All secrets are stored in a single JSON file keyed by guid
    # (avoids user input in filenames — CodeQL path-traversal).
    secrets_dir = Path(".", "local", "dapr", "secrets")
    secrets_dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 — one mkdir in _provision_local_vault, which returns 403 outside local dev
    secrets_file = secrets_dir / "secrets.json"
    all_secrets: dict[str, Any] = {}
    if secrets_file.exists():
        all_secrets = msgspec.json.decode(secrets_file.read_bytes())
    all_secrets[guid] = sensitive

    # Atomic write: stage to a sibling temp file, then rename. This avoids
    # a partial/truncated secrets.json if the process is killed mid-write.
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(secrets_dir),
            delete=False,
            mode="wb",
            suffix=".json.tmp",
        ) as tmp:
            tmp.write(msgspec.json.encode(all_secrets))
            tmp_path = tmp.name
        os.replace(tmp_path, str(secrets_file))
        tmp_path = None  # ownership transferred to secrets_file
    finally:
        if tmp_path is not None and os.path.exists(tmp_path):  # noqa: ASYNC240 — one exists() in _provision_local_vault's cleanup, which returns 403 outside local dev
            try:
                os.unlink(tmp_path)
            except OSError:  # conformance: ignore[E002] best-effort temp secrets-file cleanup; leftover file is non-fatal
                pass

    # Write non-sensitive fields to object storage
    non_sensitive["credentialSource"] = non_sensitive.get("credentialSource", "direct")
    await _config_save_to_objectstore(
        storage, guid, non_sensitive, config_type="credentials"
    )

    logger.info(
        "Provisioned local credentials: guid=%s sensitive_keys=%s non_sensitive_keys=%s",
        guid,
        sorted(sensitive.keys()),
        sorted(non_sensitive.keys()),
    )

    return JSONResponse(
        content=_wrap_response(
            {"credential_guid": guid},
            message="Credentials provisioned successfully",
        )
    )


# ---------------------------------------------------------------------------
# Route wiring: the worker's lookups for the shared route modules
# ---------------------------------------------------------------------------


def _service_temporal_client(
    state: _HandlerServiceState,
) -> Callable[[], Awaitable[Client]]:
    """*state*'s Temporal client, looked up through this module on every call.

    The route modules call the returned function rather than holding
    ``_get_temporal_client``, so a test that patches
    ``service._get_temporal_client`` is seen by every route.
    """

    async def temporal_client() -> Client:
        return await _get_temporal_client(state)

    return temporal_client


def _worker_object_routes_source(state: _HandlerServiceState) -> ObjectRoutesSource:
    """The config and file-upload routes over *state*'s object store.

    A failed read or write answers the host's classified 503
    (:func:`~application_sdk.handler.object_routes._store_failure`), so a store
    failure gets the same status and detail on the worker and the host.
    """

    def _app_name() -> str:
        from application_sdk.constants import (  # noqa: PLC0415 — cold path: only on a failed write
            APPLICATION_NAME,
        )

        return APPLICATION_NAME

    async def load_config(config_id: str, config_type: str) -> dict[str, Any] | None:
        key = _config_objectstore_key(config_id, config_type)
        try:
            # A missing key loads as None (the route's 404).
            return await _config_load_from_objectstore(
                state.storage, config_id, config_type=config_type
            )
        except Exception as exc:
            raise _store_failure(exc, "config read", _app_name(), key) from exc

    async def save_config(
        config_id: str, body: dict[str, Any], config_type: str
    ) -> bool:
        # The key first, outside the store boundary: an invalid id or type is
        # the caller's error, not the store's.
        key = _config_objectstore_key(config_id, config_type)
        try:
            return await _config_save_to_objectstore(
                state.storage, config_id, body, config_type=config_type
            )
        except Exception as exc:
            raise _store_failure(exc, "config write", _app_name(), key) from exc

    async def upload_file(key: str, local_path: str) -> None:
        from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage.ops imports execution-related
            upload_file as _upload_file,
        )

        try:
            await _upload_file(key, local_path=local_path, store=state.storage)
        except Exception as exc:
            raise _store_failure(exc, "file upload", _app_name(), key) from exc

    return ObjectRoutesSource(
        configured=lambda: state.storage is not None,
        load_config=load_config,
        save_config=save_config,
        upload_file=upload_file,
        stored_key=normalize_key,
    )


def _registry_default_entrypoint(workflow_config: WorkflowClientConfig) -> str:
    _, ep = _resolve_app_entrypoint(
        workflow_config.app_name, None, unknown_ep_status=404
    )
    return ep.name


def _registry_explicit_entrypoints(workflow_config: WorkflowClientConfig) -> list[str]:
    # Resolved INDEPENDENTLY of the default: a servable multi-entrypoint app
    # must not 404 just because the builder marked no default. A connector that
    # implements run() AND declares explicit @entrypoints gets run() forced as
    # its default, but run() has no generated manifest dir — so the explicit
    # ones, alphabetically, are the fallback.
    try:
        app_meta = AppRegistry.get_instance().get(workflow_config.app_name)
    except AppNotRegisteredError:
        return []
    return [
        ep.name
        for ep in sorted(app_meta.entry_points.values(), key=lambda e: e.name)
        if not ep.implicit
    ]


def _registry_input_contract(
    workflow_config: WorkflowClientConfig, entrypoint: str | None
) -> type[PydanticBaseModel]:
    try:
        _, ep = _resolve_app_entrypoint(
            workflow_config.app_name, entrypoint, unknown_ep_status=404
        )
    except HTTPException as exc:
        # Registry miss — the entry point may be a *marketplace* (bundle) entry
        # point that exists only as a generated contract dir on disk.
        # Filesystem-resolve it like the manifest and configmap routes do;
        # re-raise when it isn't one.
        if exc.status_code != 404 or not entrypoint:
            raise
        contract = _marketplace_entrypoint_contract(entrypoint)
        if contract is None:
            raise
        return contract
    # Prefer the generated AppInputContract over the entry point's thin runtime
    # input_type. See _published_input_contract.
    input_type = _published_input_contract(ep)
    if input_type is None:
        raise HTTPException(status_code=500, detail="Entry point has no input type.")
    return input_type


def _worker_metadata_source(
    *,
    app_name: str,
    handler: Handler,
    manifest: AppManifest | None,
    state: _HandlerServiceState,
    normalize: _RequestNormalizer,
) -> MetadataSource:
    """The metadata routes over the app registry and *state*."""
    workflow_config = state.workflow_config
    # A core.py hook wins over the handler's method, as module hooks do for
    # the other handler operations.
    handler_manifest = handler_compute_manifest(
        handler,
        lambda: workflow_config.app_name or app_name,
        secret_store=state.secret_store,
    )
    return MetadataSource(
        generated_dir=lambda: CONTRACT_GENERATED_DIR,
        app_name=lambda: workflow_config.app_name,
        fallback_app_name=app_name,
        task_queue=lambda: workflow_config.task_queue,
        deployment_name=lambda: DEPLOYMENT_NAME,
        default_entrypoint=lambda: _registry_default_entrypoint(workflow_config),
        explicit_entrypoints=lambda: _registry_explicit_entrypoints(workflow_config),
        input_contract=lambda ep: _registry_input_contract(workflow_config, ep),
        compute_manifest=lambda ep: (
            _discover_compute_manifest(ep) or handler_manifest(ep)
        ),
        programmatic_manifest=manifest,
        log=lambda: logger,
        max_fe_inputs_bytes=lambda: _MAX_FE_INPUTS_BYTES,
        normalize_body=normalize,
    )


def _local_vault_route_enabled() -> bool:
    """Whether to serve the dev-only local-vault route on this worker.

    Both an explicit opt-in (``ATLAN_ENABLE_DEV_LOCAL_VAULT``, set by
    ``run_dev_combined``) and a local deployment name. The deployment name
    alone is not enough: it defaults to ``"local"`` when
    ``ATLAN_DEPLOYMENT_NAME`` is unset or empty, which a deployed worker can be.
    """
    return _dev_local_vault_enabled() and DEPLOYMENT_NAME == LOCAL_ENVIRONMENT


def _register_local_vault_route(app: FastAPI, state: _HandlerServiceState) -> None:
    """The dev-only ``/workflows/v1/dev/local-vault`` credential provisioning route.

    Registered only when :func:`_local_vault_route_enabled`; elsewhere the
    path answers 404.
    """

    @app.post("/workflows/v1/dev/local-vault")
    async def provision_local_vault(request: Request) -> JSONResponse:
        """Provision credentials for local development (auto-generates GUID)."""
        body = await _read_json_object(request)
        guid = uuid4().hex
        return await _provision_local_vault(state.storage, guid, body)


def _register_worker_routes(
    app: FastAPI,
    state: _HandlerServiceState,
    *,
    app_name: str,
    handler: Handler,
    manifest: AppManifest | None,
    event_triggers: list[EventTriggerConfig],
    subscriptions: list[SubscriptionConfig],
    normalize: _RequestNormalizer,
    serve_workflow_start: bool,
    serve_handler_routes: bool = True,
) -> None:
    """Register the workflow, config/file, event, metadata and dev routes on *app*.

    Every route reads *state*, the service's own config, stores and Temporal
    client. *normalize* is the service's one request normalization, shared
    with the auth / check / metadata routes.

    Without *serve_handler_routes* only the Dapr callbacks are registered, and
    they answer a loopback peer only (the embedded ``daprd``).
    """
    temporal_client = _service_temporal_client(state)
    event_source = EventRoutesSource(
        app_name=app_name,
        # The same config the client was built from, so the queue an
        # event starts on is the namespace's queue for this service.
        workflow_config=lambda: state.workflow_config,
        temporal_client=temporal_client,
        event_triggers=event_triggers,
        subscriptions=subscriptions,
    )
    if not serve_handler_routes:
        register_event_routes(app, event_source, loopback_only=True)
        return
    register_workflow_routes(
        app,
        WorkflowRoutesSource(
            app_name=app_name,
            workflow_config=state.workflow_config,
            temporal_client=temporal_client,
            normalize=normalize,
        ),
        include_start=serve_workflow_start,
    )
    register_object_routes(app, _worker_object_routes_source(state))
    register_event_routes(app, event_source)
    register_metadata_routes(
        app,
        _worker_metadata_source(
            app_name=app_name,
            handler=handler,
            manifest=manifest,
            state=state,
            normalize=normalize,
        ),
    )
    if _local_vault_route_enabled():
        _register_local_vault_route(app, state)


def _register_ui_and_app_routes(
    app: FastAPI, handler: Handler, app_name: str, frontend_assets_path: str
) -> None:
    """The UI home page, the app's own routers and the static asset mount.

    Registered last: the app's routers go after every SDK route (so a
    redefinition is refused) and before the static mount (which would shadow
    them).
    """

    @app.get("/")
    async def frontend_home() -> HTMLResponse:
        # Read per request, so a replaced asset is served without a restart,
        # and in a thread: the read must not block the event loop. Not read
        # once here either: in combined mode this factory runs on the loop.
        frontend_html = await run_in_thread(_read_frontend_html, frontend_assets_path)
        if frontend_html is not None:
            return HTMLResponse(content=frontend_html)
        return HTMLResponse(
            content="<html><body><h1>UI not available</h1></body></html>",
            status_code=404,
        )

    # The app's own routers go after every SDK route (so a redefinition is
    # refused) and before the static mount (which would shadow them).
    include_app_routers_on(app, handler, app_name)

    static_dir = Path(frontend_assets_path)
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(static_dir)), name="static")
    else:
        logger.warning(
            "Static UI assets not found at %s, skipping static mount",
            static_dir,
        )


# ---------------------------------------------------------------------------
# Service factory
# ---------------------------------------------------------------------------


# The docstring deprecates this def for apps, in favour of
# server_sdk.build_asgi_app. No def-level marker fits: application_sdk/main.py
# calls this function on every app boot, so @deprecated (or an opening
# DeprecationWarning) would warn in every app, and pyright's reportDeprecated
# would flag the SDK's own boot path. Remove this suppression when main.py stops
# calling the function.
# conformance: ignore[B004] deprecated for apps; the SDK boot path still calls it
def create_app_handler_service(
    handler: Handler,
    *,
    app_name: str = "",
    app_class: type[App] | None = None,
    temporal_host: str = "",
    temporal_namespace: str = "default",
    task_queue: str = "",
    data_converter: DataConverter | None = None,
    tls_enabled: bool = False,
    tls_server_root_ca_cert_path: str = "",
    tls_client_cert_path: str = "",
    tls_client_private_key_path: str = "",
    tls_domain: str = "",
    auth_enabled: bool = False,
    auth_client_id: str = "",
    auth_client_secret: str = "",
    auth_token_url: str = "",
    auth_base_url: str = "",
    auth_scopes: str = "",
    secret_store: SecretStore | None = None,
    storage: ObjectStore | None = None,
    event_triggers: list[EventTriggerConfig] | None = None,
    subscriptions: list[SubscriptionConfig] | None = None,
    manifest: AppManifest | None = None,
    title: str = "Handler Service",
    description: str = "Per-app handler service for authentication, preflight, and metadata operations",
    version: str = "1.0.0",
    frontend_assets_path: str = "app/generated/frontend/static",
    enable_temporal_core_metrics: bool = True,
    prometheus_bind_address: str = "",
    workflow_max_timeout_hours: int | None = None,
    worker_health: WorkerHealthServer | None = None,
    serve_workflow_start: bool = False,
    serve_handler_routes: bool = True,
) -> FastAPI:
    """Create a FastAPI app for a single handler.

    .. deprecated:: 3.37
        Use :func:`server_sdk.build_asgi_app` from ``atlan-application-sdk-server``.
        It installs without the worker dependency tree and registers the handler
        routes only, so check the routes your app relies on. Removed in v4.0.

    Args:
        handler: The Handler instance to serve.
        app_name: App name for logging context.
        app_class: App class for workflow execution (enables /start, /stop, etc.).
        temporal_host: Temporal server address (e.g., "localhost:7233").
        temporal_namespace: Temporal namespace.
        task_queue: Task queue name. Defaults to the deployment's canonical queue
            (``atlan-{ATLAN_APPLICATION_NAME}-{ATLAN_DEPLOYMENT_NAME}``, see
            :func:`application_sdk.common.task_queue.derive_task_queue`), falling
            back to ``"{app_name}-queue"`` when that env is absent.
        data_converter: Optional custom Temporal DataConverter.
        secret_store: Optional secret store for credential resolution.
        storage: Optional obstore store for file uploads.
        title: OpenAPI title.
        description: OpenAPI description.
        version: API version string.
        frontend_assets_path: Path to the directory containing frontend static assets.
            Serves ``index.html`` at ``GET /`` and mounts remaining assets as static
            files. Defaults to ``"app/generated/frontend/static"``.
        enable_temporal_core_metrics: When true, ``GET /metrics`` proxies
            Temporal Rust-core metrics from ``prometheus_bind_address``.
        prometheus_bind_address: Loopback bind address for the Temporal
            Rust-core metrics endpoint. Defaults to the SDK constant.
        workflow_max_timeout_hours: Optional ceiling on workflow execution time in
            hours. When set, passed as ``execution_timeout`` to Temporal on every
            ``/workflows/v1/start`` and ``/events/v1/{event_id}`` call. ``None``
            (the default) means no SDK-level ceiling — the Temporal namespace
            default applies. Reads ``ATLAN_WORKFLOW_MAX_TIMEOUT_HOURS`` env var
            when constructed via :class:`AppConfig`; non-positive values are
            treated as ``None`` with a boot-time warning.
        worker_health: The co-hosted worker's health server, in combined mode.
            When set, ``/ready`` and ``/server/ready`` answer with the worker's
            readiness (:meth:`WorkerHealthServer.check_ready`, 503 when not
            ready), so both ports give one answer about the pod. ``None`` (the
            default, handler-only mode) keeps the static ``{"status": "ok"}``.
        serve_workflow_start: Register ``POST /workflows/v1/start``. Off by
            default: the route is unauthenticated, and production starts runs
            through Automation Engine, which submits to Temporal by task queue.
            ``application_sdk.main`` turns it on in combined mode only (local
            dev and tests), so a handler-mode service answers 404 for it.
        serve_handler_routes: Register the handler routes: auth, check,
            warmup, metadata, workflow start/stop/status/result, config, file
            upload, configmap, manifest, input contract, validate, the UI, the
            app's own routers and MCP. On by default. ``application_sdk.main``
            turns it off for a Self-Deployed Runtime worker (see
            :func:`application_sdk._env.sdr_handler_routes_enabled`): no route
            has auth, and production reaches that worker only through
            Temporal. Off, the service answers health, readiness and
            ``/metrics``, and the Dapr callbacks answer only a loopback peer;
            every other path is 404. ``serve_workflow_start`` is ignored.

    Returns:
        Configured FastAPI application.
    """
    install_observability_store_sink()

    workflow_config = WorkflowClientConfig(
        host=temporal_host,
        namespace=temporal_namespace,
        # Env derivation before the {app_name}-queue default: this value is what
        # the manifest route stamps into the DAG, so a handler constructed
        # directly (without main.py passing the worker's queue through) must still
        # land on the queue a worker started from the same env would poll — not on
        # a fifth, locally-invented shape (FND-195).
        task_queue=task_queue
        or task_queue_from_env()
        # Guarded on app_name: an unnamed handler would otherwise manufacture a
        # bare "-queue", and the manifest route would stamp that into the DAG.
        or (f"{app_name}-queue" if app_name else ""),
        app_name=getattr(app_class, "_app_name", "") if app_class is not None else "",
        app_class=app_class,
        data_converter=data_converter,
        tls_enabled=tls_enabled,
        tls_server_root_ca_cert_path=tls_server_root_ca_cert_path,
        tls_client_cert_path=tls_client_cert_path,
        tls_client_private_key_path=tls_client_private_key_path,
        tls_domain=tls_domain,
        auth_enabled=auth_enabled,
        auth_client_id=auth_client_id,
        auth_client_secret=auth_client_secret,
        auth_token_url=auth_token_url,
        auth_base_url=auth_base_url,
        auth_scopes=auth_scopes,
        enable_temporal_core_metrics=enable_temporal_core_metrics,
        prometheus_bind_address=prometheus_bind_address,
        workflow_max_timeout_hours=workflow_max_timeout_hours,
    )
    # This service's own state: every route below reads it, never a module
    # global, so a second service built in the process cannot rewire this one.
    state = _HandlerServiceState(
        workflow_config=workflow_config,
        secret_store=secret_store,
        storage=storage,
    )

    from fastapi.telemetry import (  # noqa: PLC0415 — cold path: only at handler service startup
        TelemetryConfig,
    )

    from application_sdk.constants import (  # noqa: PLC0415 — cold path: only at handler service startup
        ENABLE_MCP,
    )

    # FastAPI >=0.142 auto-configures OTLP/HTTP exporters on the global
    # providers when OTEL_EXPORTER_OTLP_ENDPOINT is set. The SDK owns those
    # providers (observability/*_adaptor.py) and exports gRPC to that endpoint,
    # so FastAPI's exporters would race ours for the process-wide TracerProvider and
    # fail against the gRPC collector. Request telemetry stays with
    # FastAPIInstrumentor below; FastAPI's native middleware defers to it.
    fastapi_telemetry: TelemetryConfig = {"auto_configure": False}

    mcp_lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None
    if ENABLE_MCP and app_name and not serve_handler_routes:
        logger.warning(
            "ENABLE_MCP is set but the handler routes are off on this "
            "Self-Deployed Runtime worker, so the MCP server is not mounted. "
            "Set %s=true to serve them",
            SDR_HANDLER_ROUTES_ENV,
        )
    elif ENABLE_MCP and app_name:
        try:
            from application_sdk.server.mcp import (  # noqa: PLC0415 — cold path: only when ENABLE_MCP set
                MCPServer,
            )
        except ModuleNotFoundError as e:
            # Only the mcp extra's own dependency (fastmcp) being absent means
            # "extra not installed". Any other ModuleNotFoundError in the import
            # chain is an unrelated broken import — re-raise it unchanged so the
            # user isn't sent to reinstall the extra when the fault is elsewhere.
            if e.name != "fastmcp" and not (e.name or "").startswith("fastmcp."):
                raise
            raise PreconditionError(
                message=(
                    "ENABLE_MCP is set but the MCP dependencies are not installed. "
                    "Install the SDK with the 'mcp' extra "
                    "(e.g. `uv add 'atlan-application-sdk[mcp]'`) or unset ENABLE_MCP."
                ),
                resource="mcp extra",
                expected_state="installed",
                actual_state="missing",
                suggested_action=(
                    "Install the SDK with the 'mcp' extra "
                    "(e.g. `uv add 'atlan-application-sdk[mcp]'`) or unset ENABLE_MCP."
                ),
                cause=e,
            ) from e

        _mcp_server = MCPServer(application_name=app_name)

        @asynccontextmanager
        async def _mcp_lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
            await _mcp_server.register_tools_from_registry(app_name)
            mcp_http = _mcp_server.server.http_app()
            async with mcp_http.lifespan(mcp_http):
                fastapi_app.mount("", mcp_http)
                yield

        mcp_lifespan = _mcp_lifespan

    # The OpenAPI schema and docs pages describe the handler routes; with those
    # off they would only advertise a surface the worker does not serve.
    docs_urls: dict[str, Any] = (
        {}
        if serve_handler_routes
        else {"openapi_url": None, "docs_url": None, "redoc_url": None}
    )
    app = FastAPI(
        title=title,
        description=description,
        version=version,
        lifespan=_service_lifespan(state, mcp_lifespan),
        telemetry=fastapi_telemetry,
        **docs_urls,
    )

    from opentelemetry.instrumentation.fastapi import (  # noqa: PLC0415 — cold path: FastAPI instrumentor wired at app creation
        FastAPIInstrumentor,
    )

    from application_sdk.server.middleware import (  # noqa: PLC0415 — cold path: middleware setup at app creation
        EXCLUDED_LOG_PATHS,
        BuildIdentityHeaderMiddleware,
        LogMiddleware,
    )

    # The SDK owns the HTTP metric contract: the documented series is the
    # stable-semconv http.server.request.duration (seconds), exported as
    # http_server_request_duration_seconds. Without this opt-in the
    # instrumentor emits the legacy http.server.duration (milliseconds), so
    # the documented PromQL returns nothing on any runtime whose environment
    # does not set it. setdefault keeps an operator's explicit value. The
    # instrumentation library reads the variable once per process, on the
    # first instrument call, so it must be set before instrument_app.
    os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http")

    # Auto-instrument HTTP server with OTel: emits http.server.request.duration,
    # http.server.active_requests, etc. with route-templated http.route labels
    # (no raw-path cardinality blowup). Metrics flow through the global
    # MeterProvider configured in observability/metrics_adaptor.py and land in
    # prometheus_client.REGISTRY via the PrometheusMetricReader.
    setattr(app.state, _SERVICE_STATE_ATTR, state)

    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls=",".join(sorted(EXCLUDED_LOG_PATHS)),
    )
    app.add_middleware(LogMiddleware)

    # An e2e image answers every request with its build identity, so a route
    # suite can check which build served it through the tenant ingress
    # (FND-6348). The ENV is the e2e carrier only: released images, which carry
    # the identity in the baked file instead, send no header.
    stamped_build_id = os.environ.get(BUILD_ID_ENV, "").strip()
    if stamped_build_id:
        app.add_middleware(BuildIdentityHeaderMiddleware, build_id=stamped_build_id)

    # One request normalization for every route that reads a body (/start,
    # /validate and the shared routes), built from the handler once.
    normalize = _worker_request_normalizer(lambda: CONTRACT_GENERATED_DIR)

    # The auth / check / metadata routes, the request contract's 422 and the
    # error boundary are ONE implementation shared with the consolidated API host
    # (application_sdk.handler.routes). The worker reports /check outcomes through
    # the preflight gate's emitters so the setup funnel keeps its rows.
    if serve_handler_routes:
        register_handler_routes(
            app,
            handler,
            app_name=app_name,
            secret_store=state.secret_store,
            observer=_GatePreflightObserver(app_name),
            include_app_routers=False,
            normalize=normalize,
            warmup_ceiling=(
                None
                if app_class is None
                else app_class.preflight_warmup_ceiling_seconds
            ),
            warmup_probe_timeout=(
                None
                if app_class is None
                else app_class.preflight_warmup_probe_timeout_seconds
            ),
        )

    _register_worker_routes(
        app,
        state,
        app_name=app_name,
        handler=handler,
        manifest=manifest,
        event_triggers=list(event_triggers or []),
        subscriptions=list(subscriptions or []),
        normalize=normalize,
        serve_workflow_start=serve_workflow_start,
        serve_handler_routes=serve_handler_routes,
    )

    # ------------------------------------------------------------------
    # Health probes
    # ------------------------------------------------------------------

    @app.get("/health")
    @app.get("/server/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy"}

    @app.get("/ready")
    @app.get("/server/ready")
    async def ready() -> Response:
        # Combined mode: one probe model per pod. The worker port's /ready is the
        # source of truth; this port mirrors it rather than answering on its own.
        if worker_health is None:
            return JSONResponse({"status": "ok"})
        status = await worker_health.check_ready()
        return JSONResponse(
            status.to_dict(),
            status_code=200 if status.healthy else 503,
        )

    # ------------------------------------------------------------------
    # Prometheus metrics
    # ------------------------------------------------------------------

    @app.get("/metrics")
    async def prometheus_metrics() -> Response:
        """Expose application metrics in Prometheus exposition format.

        Merges two sources into a single response:
        1. The OTel ``PrometheusMetricReader`` registry — covers HTTP metrics
           from FastAPIInstrumentor, the worker's ``MetricsInterceptor``, and
           any custom user metrics via ``application_sdk.observability.metrics``.
        2. The Temporal Runtime's loopback Prometheus endpoint — proxies the
           Rust-core metrics when enabled and reachable (gRPC client-call
           latencies on the server, workflow / activity task latencies,
           sticky cache, etc.) so combined pods have a single scrape target.
        """
        from prometheus_client import (  # noqa: PLC0415 — cold path: prometheus only when /metrics is hit
            REGISTRY,
            generate_latest,
        )

        from application_sdk.constants import (  # noqa: PLC0415 — cold path: only when /metrics is hit
            TEMPORAL_CORE_METRICS_MAX_BYTES,
            TEMPORAL_CORE_METRICS_PROXY_TIMEOUT_SECONDS,
            TEMPORAL_PROMETHEUS_BIND_ADDRESS,
        )

        temporal_metrics_body: bytes | None = None

        temporal_bind_address = (
            prometheus_bind_address or TEMPORAL_PROMETHEUS_BIND_ADDRESS
        )
        if enable_temporal_core_metrics and temporal_bind_address:
            temporal_metrics_url = f"http://{temporal_bind_address}/metrics"
            import httpx  # noqa: PLC0415 — cold path: only when Temporal Rust-core proxy enabled

            from application_sdk.observability.temporal_core_metrics import (  # noqa: PLC0415 — cold path: only when Temporal Rust-core proxy enabled
                CoreMetricsBody,
                fetch_core_metrics,
            )

            try:
                # Bounded read: a high-cardinality core exporter must not
                # balloon handler memory on every scrape.
                read = await fetch_core_metrics(
                    temporal_metrics_url,
                    timeout_s=TEMPORAL_CORE_METRICS_PROXY_TIMEOUT_SECONDS,
                    max_bytes=TEMPORAL_CORE_METRICS_MAX_BYTES,
                )
            except httpx.HTTPError as exc:
                # Handler-only mode disables this proxy; enabled proxy failures are unexpected.
                _record_proxy_failure(
                    type(exc).__name__,
                    "Temporal core metrics proxy request failed for %s; serving /metrics without Temporal core series",
                    temporal_metrics_url,
                    exc_info=True,
                )
            else:
                if isinstance(read, CoreMetricsBody):
                    temporal_metrics_body = read.body
                else:
                    _record_proxy_failure(
                        read.reason,
                        "Temporal core metrics proxy got %s from %s (cap %d bytes); serving /metrics without Temporal core series",
                        read.reason,
                        temporal_metrics_url,
                        TEMPORAL_CORE_METRICS_MAX_BYTES,
                    )

        body = generate_latest(REGISTRY)
        if temporal_metrics_body:
            body = body + b"\n" + temporal_metrics_body

        return Response(
            content=body,
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    if serve_handler_routes:
        _register_ui_and_app_routes(app, handler, app_name, frontend_assets_path)
    else:
        logger.info(
            "Self-Deployed Runtime: serving only health, readiness, /metrics "
            "and loopback Dapr callbacks over HTTP; the handler routes are off. "
            "Set %s=true to serve them",
            SDR_HANDLER_ROUTES_ENV,
        )

    # FND-3334: the setup form's SageV2 warmup flag and the handler must agree.
    # Reported once at startup; never allowed to break the service.
    # Entry points come from the generated tree, not the app registry:
    # importing the registry loads execution code, which the handler process
    # must never do (FND-3280).
    try:
        warn_on_warmup_flag_drift(
            generated_entrypoints(), lambda ep: has_warmup(handler, ep)
        )
    except Exception:
        logger.warning(
            "Could not compare setup forms' warmup flags with the handler",
            exc_info=True,
        )

    # FND-5235: name every per-entry-point hook that is shadowing a Handler
    # method or being ignored, once, where an operator reads it.
    try:
        audit_entrypoint_hooks(handler, generated_entrypoints(), serves_core_hooks=True)
    except Exception:
        logger.warning(
            "Could not check the per-entry-point hooks against the handler",
            exc_info=True,
        )

    return app


@_deprecation.deprecated(
    "run_app_handler_service is deprecated; use server_sdk.build_asgi_app with "
    "your own uvicorn.run instead — the consolidated host owns the run loop. "
    "Will be removed in v4.0.0."
)
def run_app_handler_service(
    handler: Handler,
    *,
    host: str = "0.0.0.0",
    port: int = 8000,
    log_level: str = "info",
    **kwargs: Any,
) -> None:
    """Create and run the handler service with uvicorn.

    .. deprecated:: 3.37
        Use :func:`server_sdk.build_asgi_app` with your own ``uvicorn.run``. The
        consolidated host owns the run loop, so ``atlan-application-sdk-server``
        ships no blocking entry point. Removed in v4.0.0.

    Convenience wrapper around ``create_app_handler_service()`` that blocks
    until the server is stopped. All keyword arguments are forwarded to
    ``create_app_handler_service()``.

    Args:
        handler: The Handler instance to serve.
        host: Bind host (default: "0.0.0.0").
        port: Bind port (default: 8000).
        log_level: Uvicorn log level (default: "info").
        **kwargs: Additional keyword arguments forwarded to
            ``create_app_handler_service()``.
    """
    _run_app_handler_service(
        handler, host=host, port=port, log_level=log_level, **kwargs
    )


def _run_app_handler_service(
    handler: Handler,
    *,
    host: str = "0.0.0.0",
    port: int = 8000,
    log_level: str = "info",
    **kwargs: Any,
) -> None:
    """The SDK's own handler-mode run loop (``application_sdk.main``).

    The body of the deprecated :func:`run_app_handler_service`, kept apart so
    starting handler mode does not warn about a deprecation the app cannot act on.
    """
    import uvicorn  # noqa: PLC0415 — cold path: uvicorn only when starting standalone server

    app = create_app_handler_service(handler, **kwargs)
    uvicorn.run(app, host=host, port=port, log_level=log_level)
