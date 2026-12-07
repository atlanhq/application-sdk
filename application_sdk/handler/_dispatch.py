"""Resolve which callable answers a handler op for an entry point.

One resolution for every surface that runs a handler op: the HTTP routes
(``application_sdk.handler.routes``, shared by the worker's handler service and
the consolidated API host) and the SDR Temporal activities
(``application_sdk.execution._temporal.sdr``). Before this module the SDR
activities called ``Handler.test_auth`` / ``Handler.fetch_metadata`` directly, so
a per-entrypoint ``app.<segment>.handler`` hook ran over HTTP and was silently
skipped over SDR.

This module is part of the api slice's core: it must not import Temporal or any
worker-only module, so it ships in ``atlan-application-sdk-api``.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Literal, cast, overload

from application_sdk import _deprecation
from application_sdk._logging import get_logger
from application_sdk.errors.leaves import InvalidInputError
from application_sdk.handler.base import DefaultHandler, Handler
from application_sdk.handler.context import HandlerContext
from application_sdk.handler.contracts import (
    AuthInput,
    AuthOutput,
    MetadataInput,
    MetadataOutput,
    PreflightInput,
    PreflightOutput,
    WarmupInput,
    WarmupObservation,
)

# Named for application_sdk.handler.service: discovery moved from there (via
# routes.py) and keeps its logger name, so its debug line is unchanged.
logger = get_logger("application_sdk.handler.service")

# ``\Z``, not ``$``: ``$`` also matches before a trailing newline, so
# ``"export\n"`` would pass and then miss discovery instead of being refused.
_ENTRYPOINT_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*\Z")

HandlerFn = Callable[[Any, HandlerContext], Awaitable[Any]]

HandlerOp = Literal["test_auth", "preflight_check", "fetch_metadata", "warmup"]

_HANDLER_OPS: tuple[HandlerOp, ...] = (
    "test_auth",
    "preflight_check",
    "fetch_metadata",
    "warmup",
)


def entrypoint_module_segment(name: str) -> str:
    """Kebab-case entry-point name → its Python module segment (``a-b`` → ``a_b``).

    Same conversion as ``application_sdk.app.entrypoint.entrypoint_module_segment``.
    """
    return name.replace("-", "_")


def _import_optional_app_module(dotted: str) -> ModuleType | None:
    """Import an optional consumer-owned module by dotted path.

    Returns ``None`` only when the module *itself* (or one of its parent
    packages) is absent — the expected "this app ships no such hook" case.
    Re-raises when the module exists but fails to import: a transitive
    ``ModuleNotFoundError`` (a missing dependency named somewhere other than the
    target's own dotted path) or any other ``ImportError`` is a real bug in the
    connector's code and must surface, not be silently swallowed into a
    fall-through.
    """
    import importlib  # noqa: PLC0415 — cold path: per-entrypoint discovery only

    try:
        return importlib.import_module(dotted)
    except ModuleNotFoundError as exc:  # conformance: ignore[E008] re-raises if missing dep is not the target module itself
        missing = exc.name or ""
        # Swallow only if what's missing is the target or one of its parents
        # (e.g. ``app``, ``app.<segment>``, ``app.<segment>.core``).
        if missing == dotted or dotted.startswith(f"{missing}."):
            return None
        raise


def _discover_handler_fn(
    entrypoint: str, app_package: str, fn_name: str
) -> HandlerFn | None:
    """Look for a per-entrypoint handler function.

    Convention: ``app.<segment>.handler.<fn_name>`` where ``segment`` is
    :func:`~application_sdk.app.entrypoint.entrypoint_module_segment` of the
    entry-point name and ``fn_name`` is one of ``"test_auth"``,
    ``"preflight_check"``, ``"fetch_metadata"``, ``"warmup"``. Multi-entrypoint apps that
    need *per-entrypoint* lifecycle hooks drop a ``handler.py`` next to their
    package's hand-written code with::

        async def test_auth(input: AuthInput, ctx: HandlerContext) -> AuthOutput: ...
        async def preflight_check(input: PreflightInput, ctx: HandlerContext) -> PreflightOutput: ...
        async def fetch_metadata(input: MetadataInput, ctx: HandlerContext) -> MetadataOutput: ...
        async def warmup(input: WarmupInput, ctx: HandlerContext) -> WarmupObservation: ...

    The dispatch is best-effort: if the per-entrypoint module / attribute
    is absent, the caller falls through to the app-level ``Handler`` instance
    (``DefaultHandler`` if no custom handler is configured), preserving
    today's single-entrypoint behavior 1:1.

    Precedence & silent fall-through — important when reasoning about which
    code actually runs (mirrored in ``docs/concepts/handlers.md``):

    - When a per-entrypoint ``<fn_name>`` exists, it **pre-empts** the
      app-level ``Handler.<fn_name>`` for that entry point. Defining both
      silently runs the module one; the class method never executes.
    - Resolution is per-op: a module that defines only ``fetch_metadata``
      leaves ``test_auth`` / ``preflight_check`` falling back to the
      app-level ``Handler`` — one entry point can be split across two files.
    - A wrong name or a non-``async`` ``def`` does not match (see the
      ``iscoroutinefunction`` check below) and falls through rather than
      erroring at request time.

    Per request these are logged at DEBUG only. :func:`audit_entrypoint_hooks`
    runs once at service start and WARNs about each sync hook and each hook
    that shadows an overridden ``Handler`` method, for the entry points the
    services pass it (those with a generated setup form).

    Returns the callable or ``None`` if absent.
    """

    segment = entrypoint_module_segment(entrypoint)
    module = _import_optional_app_module(f"{app_package}.{segment}.handler")
    if module is None:
        return None
    fn = getattr(module, fn_name, None)
    # The dispatch ``await``s the result, so require a coroutine function — a
    # sync ``def`` falls through to the app-level Handler rather than blowing up
    # with a TypeError at request time.
    if fn is not None and not inspect.iscoroutinefunction(fn):
        logger.debug(
            "%s.%s.%s found but not async; falling through to app-level Handler",
            app_package,
            segment,
            fn_name,
        )
    return cast("HandlerFn | None", fn if inspect.iscoroutinefunction(fn) else None)


@overload
def resolve_handler_op(
    handler: Handler,
    op: Literal["test_auth"],
    entrypoint: str,
    *,
    app_package: str = ...,
) -> Callable[[AuthInput, HandlerContext], Awaitable[AuthOutput]]: ...
@overload
def resolve_handler_op(
    handler: Handler,
    op: Literal["preflight_check"],
    entrypoint: str,
    *,
    app_package: str = ...,
) -> Callable[[PreflightInput, HandlerContext], Awaitable[PreflightOutput]]: ...
@overload
def resolve_handler_op(
    handler: Handler,
    op: Literal["fetch_metadata"],
    entrypoint: str,
    *,
    app_package: str = ...,
) -> Callable[[MetadataInput, HandlerContext], Awaitable[MetadataOutput]]: ...
@overload
def resolve_handler_op(
    handler: Handler,
    op: Literal["warmup"],
    entrypoint: str,
    *,
    app_package: str = ...,
) -> Callable[[WarmupInput, HandlerContext], Awaitable[WarmupObservation]]: ...
def resolve_handler_op(
    handler: Handler,
    op: HandlerOp,
    entrypoint: str,
    *,
    app_package: str = "app",
) -> HandlerFn:
    """Return the callable that answers ``op`` for ``entrypoint``.

    A per-entrypoint ``<app_package>.<segment>.handler.<op>`` hook wins (see
    :func:`_discover_handler_fn` for the precedence rules); otherwise the
    app-level ``handler.<op>`` answers. Both come back with the hook signature
    ``(input, ctx)`` so callers invoke them the same way; the ``Handler`` method
    ignores ``ctx`` (it reads ``self.context``, bound by the caller).

    An empty ``entrypoint`` (single-entrypoint apps, older orchestrators) goes
    straight to ``handler``.

    Raises:
        InvalidInputError: ``entrypoint`` is non-empty and not a valid entry-point
            name. The name becomes part of a module path, so a malformed one is
            refused rather than imported. The HTTP routes reject it with a 400
            before calling this.
    """
    if entrypoint:
        if not _ENTRYPOINT_NAME_RE.match(entrypoint):
            raise InvalidInputError(
                message="Invalid entrypoint name",
                field="entrypoint",
                constraint=_ENTRYPOINT_NAME_RE.pattern,
            )
        fn = _discover_handler_fn(entrypoint, app_package, op)
        if fn is not None:
            return fn
    method: Callable[[Any], Awaitable[Any]] = getattr(handler, op)

    async def call_handler(input: object, ctx: HandlerContext) -> object:
        return await method(input)

    return call_handler


HookProblem = Literal["not_async", "shadows_handler", "not_served"]
"""Why a per-entry-point hook does not do what its author expects.

``not_async``
    A sync ``def`` with a hook's name: dispatch ignores it.
``shadows_handler``
    The hook pre-empts a ``Handler`` method the app overrides, so that method
    never runs for the entry point.
``not_served``
    A ``core.compute_manifest`` hook on the consolidated API host, which never
    runs it.
"""


@dataclass(frozen=True)
class HookFinding:
    """One per-entry-point hook that is shadowing or being ignored."""

    entrypoint: str
    hook: str
    """Dotted path of the hook, e.g. ``app.asset_export.handler.test_auth``."""
    problem: HookProblem


def _overrides(handler: Handler, op: str) -> bool:
    """Whether the app's handler class implements *op* itself.

    ``DefaultHandler``'s pass-through answers do not count: an app on
    ``DefaultHandler`` has nothing for a module hook to shadow.
    """
    impl = getattr(type(handler), op)
    return impl is not getattr(Handler, op) and impl is not getattr(DefaultHandler, op)


def _module_hooks(dotted: str, names: Iterable[str]) -> dict[str, object]:
    """The attributes of module *dotted* named in *names* (absent module: none).

    A module that exists but fails to import is reported and skipped, so one
    broken entry point does not hide the findings for the others; the same
    import raises again when a request reaches it.
    """
    try:
        module = _import_optional_app_module(dotted)
    except Exception:  # reported below; the request path re-raises the same error
        logger.warning(
            "Could not import %s to check its per-entry-point hooks",
            dotted,
            exc_info=True,
        )
        return {}
    if module is None:
        return {}
    return {name: getattr(module, name) for name in names if hasattr(module, name)}


def audit_entrypoint_hooks(
    handler: Handler,
    entrypoints: Iterable[str],
    *,
    app_package: str = "app",
    serves_core_hooks: bool,
) -> list[HookFinding]:
    """WARN about every per-entry-point hook that is shadowing or ignored.

    Run once at service start, so what per request is only a DEBUG line (or
    nothing) is named where an operator reads it. For each entry point it
    resolves the module hooks eagerly:

    - ``<app_package>.<segment>.handler.<op>`` for each handler op, and
      ``<app_package>.<segment>.core.compute_manifest``.
    - A sync ``def`` under a hook name is ignored by dispatch (``not_async``).
    - An ``async`` hook for an op the app's ``Handler`` also overrides wins,
      so the method never runs for that entry point (``shadows_handler``).
    - With *serves_core_hooks* false (the consolidated API host), any
      ``core.compute_manifest`` is never run (``not_served``). With it true
      (the worker), each one also gets a deprecation notice: the hook is
      removed in v4.0.0 in favour of ``Handler.compute_manifest``.

    Entry points that are empty (the single-entry-point app) or malformed are
    skipped: dispatch never looks up a module for them.

    Args:
        handler: The app's handler instance.
        entrypoints: The entry points to check. Both services pass
            :func:`~application_sdk.common._generated_tree.form_entrypoints`,
            so an entry point without a generated setup form is not checked.
        app_package: Package holding the per-entry-point modules.
        serves_core_hooks: Whether this service runs ``core.compute_manifest``
            hooks (the worker's handler service does, the API host does not).

    Returns:
        The findings, in the order they were logged.
    """
    findings: list[HookFinding] = []
    for entrypoint in entrypoints:
        if not entrypoint or not _ENTRYPOINT_NAME_RE.match(entrypoint):
            continue
        segment = entrypoint_module_segment(entrypoint)
        handler_module = f"{app_package}.{segment}.handler"
        for op, fn in _module_hooks(handler_module, _HANDLER_OPS).items():
            findings.extend(
                _check_hook(handler, entrypoint, f"{handler_module}.{op}", fn)
            )
        core_module = f"{app_package}.{segment}.core"
        for fn in _module_hooks(core_module, ("compute_manifest",)).values():
            hook = f"{core_module}.compute_manifest"
            if not serves_core_hooks:
                findings.append(HookFinding(entrypoint, hook, "not_served"))
                continue
            _warn_core_hook_deprecated(hook)
            findings.extend(_check_hook(handler, entrypoint, hook, fn))
    for finding in findings:
        _log_finding(handler, finding)
    return findings


def _check_hook(
    handler: Handler, entrypoint: str, hook: str, fn: object
) -> list[HookFinding]:
    """What is wrong with the hook *fn* found at *hook*, if anything."""
    if not inspect.iscoroutinefunction(fn):
        return [HookFinding(entrypoint, hook, "not_async")]
    if _overrides(handler, hook.rsplit(".", 1)[1]):
        return [HookFinding(entrypoint, hook, "shadows_handler")]
    return []


def _warn_core_hook_deprecated(hook: str) -> None:
    """Deprecation notice for a ``core.compute_manifest`` hook on the worker.

    The hook runs only on the worker, never on the consolidated API host, so an
    app that has one serves two different manifests depending on which host
    answers. ``Handler.compute_manifest`` runs on both.
    """
    _deprecation.warn_deprecated(
        "The per-entry-point core.compute_manifest hook",
        "Handler.compute_manifest (branch on input.entrypoint)",
        "4.0.0",
        note="the consolidated API host never runs it",
    )
    logger.warning(
        "%s is deprecated and will be removed in v4.0.0: the consolidated API "
        "host never runs it. Move it to Handler.compute_manifest and branch on "
        "input.entrypoint.",
        hook,
    )


def _log_finding(handler: Handler, finding: HookFinding) -> None:
    op = finding.hook.rsplit(".", 1)[1]
    method = f"{type(handler).__name__}.{op}"
    if op == "compute_manifest" and not _overrides(handler, op):
        # Handler.compute_manifest not overridden: the generated manifest is served.
        method = "the generated manifest"
    if finding.problem == "not_async":
        logger.warning(
            "%s is a sync def, so it is ignored and entry point %s is answered "
            "by %s instead. Make it async def.",
            finding.hook,
            finding.entrypoint,
            method,
        )
    elif finding.problem == "shadows_handler":
        logger.warning(
            "%s pre-empts %s for entry point %s, so that method never runs for "
            "it. Keep only one of the two.",
            finding.hook,
            method,
            finding.entrypoint,
        )
    else:
        logger.warning(
            "%s never runs on the consolidated API host, which answers entry "
            "point %s with %s. Move it to Handler.compute_manifest.",
            finding.hook,
            finding.entrypoint,
            method,
        )


def mirror_template_key(metadata_input: MetadataInput) -> MetadataInput:
    """Copy the widget routing key onto ``object_filter`` when that is empty.

    The widget routing key (``metadataTemplateKey`` / ``type`` on the wire) lands
    in its documented home, ``metadata_template_key``, via the field's
    validation alias. Per-entrypoint hooks that read the legacy ``object_filter``
    (e.g. asset-export-advanced's tags vs connectors vs typenames widgets) keep
    working because it is mirrored there. New hooks can read
    ``metadata_template_key`` directly. Returns a copy; the input is not mutated.
    """
    if not metadata_input.object_filter and metadata_input.metadata_template_key:
        return metadata_input.model_copy(
            update={"object_filter": metadata_input.metadata_template_key}
        )
    return metadata_input
