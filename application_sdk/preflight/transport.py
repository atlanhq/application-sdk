"""The one seam a preflight surface reaches an app's handler through (FND-3280).

Imports run worker → handler only, and the handler is moving to a shared pod
that serves every app. A surface's two calls into the handler —
``preflight_check`` and ``warmup`` — therefore go through
:class:`PreflightTransport` rather than a ``Handler`` the surface holds
directly, so the in-process call today and an HTTP call to the handler pod
later are interchangeable without touching the surface.

The runner (:mod:`application_sdk.preflight.runner`) keeps everything that is
not the call itself: the budget (the call is waited on with ``asyncio.wait``
and cancelled at the deadline, never awaited past it), cancellation, the tier
filter and the typed-output check. The surface keeps credential resolution and
``FailureCategory`` attribution of whatever the call returns or raises. A
transport only carries one input to the handler and one result back.

The in-process transport resolves each call through
:func:`~application_sdk.handler._dispatch.resolve_handler_op`, the resolver the
HTTP routes and SDR's ``test_auth`` and ``fetch_metadata`` already use, so a
per-entrypoint module hook (``app.<segment>.handler.preflight_check`` or
``.warmup``) answers on every surface that calls through it: the worker gate,
SDR test-connection and HTTP ``/check`` on the worker and on the API host
(FND-4114).

Nothing here imports Temporal, storage or worker code, so the api distribution
can import it. ``execution/_temporal/preflight_transport.py`` re-exports both
names from here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

from application_sdk.errors.leaves import InternalError
from application_sdk.handler._dispatch import (
    HandlerOp,
    _discover_handler_fn,
    resolve_handler_op,
)
from application_sdk.handler.context import HandlerContext, get_handler_context
from application_sdk.handler.contracts import (
    PreflightInput,
    PreflightOutput,
    WarmupInput,
    WarmupObservation,
)

if TYPE_CHECKING:
    from application_sdk.handler.base import Handler

__all__ = ["InProcessPreflightTransport", "PreflightTransport"]


class PreflightTransport(Protocol):
    """How a preflight surface calls an app's preflight handler.

    Every input and output is an existing handler contract —
    :class:`~application_sdk.handler.contracts.PreflightInput` or
    :class:`~application_sdk.handler.contracts.WarmupInput` in,
    :class:`~application_sdk.handler.contracts.PreflightOutput` or
    :class:`~application_sdk.handler.contracts.WarmupObservation` back. These are
    already serialisable wire contracts (the ``/workflows/v1/check`` and
    ``/workflows/v1/warmup`` routes take and return them as JSON), so an HTTP
    transport is a drop-in implementation of this protocol, not a new contract.

    A transport raises what the handler raised (or, remotely, the typed
    ``AppError`` the response carried); the surface attributes it. It must stay
    cancellable at an await point, because the runner cancels an overrunning
    call rather than waiting for it.

    A :class:`~application_sdk.handler.base.Handler` satisfies this protocol
    structurally, so passing one where a transport is expected is the
    in-process call. The worker wraps it in :class:`InProcessPreflightTransport`
    to make that choice explicit.
    """

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        """Run the handler's preflight checks for *input*."""
        ...

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        """Probe the source's compute once, pushing its warmup forward."""
        ...


class InProcessPreflightTransport:
    """The default transport: call an app's handler in this process.

    Each call goes to what
    :func:`~application_sdk.handler._dispatch.resolve_handler_op` resolves for
    the input's ``entrypoint``: the entry point's module hook
    (``<app_package>.<segment>.handler.preflight_check`` or ``.warmup``) when it
    has one, else the ``Handler`` method. A hook is called with the
    :class:`~application_sdk.handler.context.HandlerContext` the caller bound,
    as every surface does before calling (the runner, the gate's warmup probe,
    HTTP's ``/check`` and ``/warmup``). A call that reaches the ``Handler``
    method needs no bound context, as before hooks were resolved here; one that
    reaches a hook with none bound raises ``InternalError``.

    ``app_package`` names the package that holds the per-entrypoint modules:
    ``app`` on the worker, the app's api package on the host.
    """

    def __init__(self, handler: Handler, *, app_package: str = "app") -> None:
        self.handler = handler
        self.app_package = app_package

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        run = resolve_handler_op(
            self.handler,
            "preflight_check",
            input.entrypoint,
            app_package=self.app_package,
        )
        return await run(input, self._context_for("preflight_check", input.entrypoint))

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        run = resolve_handler_op(
            self.handler, "warmup", input.entrypoint, app_package=self.app_package
        )
        return await run(input, self._context_for("warmup", input.entrypoint))

    def _context_for(self, op: HandlerOp, entrypoint: str) -> HandlerContext:
        """The context to hand the resolved callable.

        The bound one when there is one. With none bound, a call that resolves
        to the ``Handler`` method still works as it always has (the method
        reads ``self.context`` and ignores the argument), so a direct caller of
        this transport keeps working. Only a module hook, which takes the
        context as its second argument, needs one bound.
        """
        context = get_handler_context()
        if context is not None:
            return context
        if entrypoint and _discover_handler_fn(entrypoint, self.app_package, op):
            raise InternalError(
                message=(
                    f"Preflight transport called the {op} hook for entry point "
                    f"{entrypoint!r} with no HandlerContext bound; bind one "
                    "(bind_invocation_context) before calling the handler"
                ),
                retryable=False,
                component="preflight_transport",
            )
        # The Handler method ignores the context argument.
        return cast("HandlerContext", None)
