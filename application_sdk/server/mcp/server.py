"""
MCP Server implementation using FastMCP for Atlan Application SDK.

This module provides the MCPServer class that automatically discovers
activities marked with @mcp_tool decorators and mounts them on FastAPI
using streamable HTTP transport.
"""

import asyncio
import functools
import inspect
import traceback
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.http import StarletteWithLifespan

from application_sdk.app.base import App, _remove_run_scratch_dir
from application_sdk.app.context import AppContext, TaskExecutionContext
from application_sdk.app.registry import _running_app_name
from application_sdk.app.task import TaskMetadata
from application_sdk.common.build_identity import build_identity
from application_sdk.constants import MCP_METADATA_KEY
from application_sdk.errors.base import AppError, redact_secrets
from application_sdk.execution.heartbeat import NoopHeartbeatController
from application_sdk.execution.retry import resolve_activity_time_bounds
from application_sdk.observability.correlation import get_correlation_context
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.server.mcp.models import MCPMetadata

__all__ = [
    "MCPServer",
]

logger = get_logger(__name__)


# Bounds for the failure log: how many chained exceptions it walks, and how
# many frames (innermost kept) it prints per exception.
_LOG_CHAIN_MAX = 8
_LOG_FRAMES_MAX = 20


def _caller_text(exc: Exception, tool_name: str) -> str:
    """The sanitized text the MCP caller receives for a tool failure.

    - an ``AppError`` → its ``CATEGORY.CODE`` and its redacted ``message``
      (never ``str(exc)``, which for a legacy error also carries the cause);
    - a ``ToolError`` the tool raised on purpose → its text, redacted;
    - anything else → a fixed message that names the tool and nothing more.
    """
    if isinstance(exc, AppError):
        return f"{exc.qualified_code}: {redact_secrets(exc.message)}"
    if isinstance(exc, ToolError):
        return redact_secrets(str(exc))
    return f"Tool {tool_name!r} failed with an internal error"


def _failure_log_detail(exc: BaseException) -> str:
    """Describe a failure from SDK-controlled parts only, for the server log.

    Exception messages are free text a driver or library writes, and
    :func:`redact_secrets` is a denylist that cannot recognise every secret
    (a bare token after a word, say). So the log never carries one: it holds
    the type name and the frames (``file:line in function``, no source text)
    of each exception along the ``__cause__``/``__context__`` chain. The text
    the caller was answered with is logged beside it, so an ``AppError``'s
    code and message are still there.
    """
    lines: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if len(seen) >= _LOG_CHAIN_MAX:
            lines.append("  … (further chained exceptions omitted)")
            break
        seen.add(id(current))
        prefix = "" if current is exc else "caused by "
        lines.append(f"{prefix}{type(current).__module__}.{type(current).__qualname__}")
        frames = traceback.extract_tb(current.__traceback__)[-_LOG_FRAMES_MAX:]
        lines.extend(f"  at {f.filename}:{f.lineno} in {f.name}" for f in frames)
        current = current.__cause__ or current.__context__
    return "\n".join(lines)


def _tool_error_for(exc: Exception, tool_name: str, app_name: str) -> ToolError:
    """Log a tool's failure through the SDK logger and build what the caller sees.

    The MCP caller is an AI client outside the pod; it gets
    :func:`_caller_text`. The SDK log, the only server-side record of the call,
    gets that text plus :func:`_failure_log_detail`, and never the raw
    exception message.
    """
    text = _caller_text(exc, tool_name)
    # conformance: ignore[L009] boundary handler logs the exception's type chain and frames (no free-text message) then answers the MCP caller with a sanitized ToolError; the log is the only server-side record.
    logger.error(
        "MCP tool %s failed for app %s, answered %r\n%s",
        tool_name,
        app_name,
        text,
        _failure_log_detail(exc),
    )
    return ToolError(text)


def _timeout_error_for(tool_name: str, app_name: str, timeout: float) -> ToolError:
    """Log a call cancelled at its time bound and build what the caller sees.

    The text names the tool and the bound, nothing from the call itself, so
    the caller can tell a timeout from a failure and retry with a narrower ask.
    """
    text = f"Tool {tool_name!r} timed out after {timeout:g}s"
    logger.error(
        "MCP tool %s timed out for app %s after %gs; the call was cancelled",
        tool_name,
        app_name,
        timeout,
    )
    return ToolError(text)


def _guard_tool_errors(
    tool_name: str, app_name: str, func: Callable[..., Any], timeout: float
) -> Callable[..., Any]:
    """Wrap a tool callable to bound its time and keep raw exception text off the wire.

    The call is cancelled once it has run *timeout* seconds, and answered with
    :func:`_timeout_error_for`. The bound is enforced here rather than through
    ``FastMCP.tool(timeout=)``: fastmcp answers its own timeout with a masked
    "Error calling tool" that does not say it timed out, and logs it with a
    traceback through its stdlib logger, outside the SDK's.

    fastmcp answers an unhandled exception with ``str(exc)``, and logs its
    traceback through its own stdlib logger, outside the SDK's redaction. The
    wrapper turns every failure into the sanitized ``ToolError`` from
    :func:`_tool_error_for` (``from None``, so the original is not chained),
    which fastmcp passes through as-is and logs without a traceback.
    ``functools.wraps`` keeps the signature fastmcp builds the schema from.

    *func* is a coroutine function: ``@task`` accepts only ``async def``
    methods, and :func:`_bind_task_for_mcp` keeps that.
    """

    @functools.wraps(func)
    async def _guarded(*args: object, **kwargs: object) -> object:
        deadline = asyncio.timeout(timeout)
        try:
            async with deadline:
                result = await func(*args, **kwargs)
        except TimeoutError as exc:
            if not deadline.expired():
                # The tool itself raised TimeoutError (a driver's, say): a
                # failure like any other, not this bound expiring.
                raise _tool_error_for(exc, tool_name, app_name) from None
            raise _timeout_error_for(tool_name, app_name, timeout) from None
        except Exception as exc:  # noqa: BLE001 — the MCP error boundary: logged, then answered as a sanitized ToolError
            raise _tool_error_for(exc, tool_name, app_name) from None
        if deadline.expired():
            # The tool caught the cancellation and returned anyway: its
            # result arrived past the bound, so it is not a success.
            raise _timeout_error_for(tool_name, app_name, timeout)
        return result

    return _guarded


#: Prefix of the workflow ID an MCP tool call runs under; the tool name follows.
_MCP_WORKFLOW_ID_PREFIX = "mcp-"


def _mcp_workflow_id(tool_name: str) -> str:
    """The workflow ID an MCP call to *tool_name* runs under: ``mcp-<tool name>``."""
    return f"{_MCP_WORKFLOW_ID_PREFIX}{tool_name}"


async def _call_with_bound_context(
    app_instance: App,
    app_name: str,
    app_version: str,
    task_name: str,
    workflow_id: str,
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> object:
    """Run one MCP tool call with an app and task context bound, as an activity does.

    A task reads ``self.logger``, ``self.context.run_id``, ``self.task_context``
    and the stores; all of them raise ``AppContextError`` on a bare instance.
    So each call gets the context the Temporal activity path builds, minus what
    only Temporal supplies:

    - a fresh ``run_id`` per call, under the workflow ID ``mcp-<tool name>``
      (no workflow owns the call; the prefix lets logs and dashboards pick
      MCP calls out, by tool);
    - the correlation ID from the request's correlation context, else the run ID;
    - the process's infrastructure (state, secret and object stores);
    - a local heartbeat controller: heartbeats go nowhere, and only the
      call's own last details can be read back (a call is never retried);
    - ``workflow_id`` bound on the context logger. ``AppContext.logger`` binds
      only the app name, run ID and correlation ID, and no Temporal execution
      context exists to add the workflow ID, so without this a task's
      ``self.logger`` records could not be told apart as MCP calls.

    The call's scratch directory is removed when the call ends; no run-state
    sweeper ever sees an MCP call, so nothing else would remove it.
    """
    run_id = str(uuid4())
    corr_ctx = get_correlation_context()
    app_context = AppContext(
        app_name=app_name,
        app_version=app_version,
        build_id=build_identity(),
        run_id=run_id,
        workflow_id=workflow_id,
        correlation_id=corr_ctx.correlation_id if corr_ctx else "",
    )
    app_context._attach_infrastructure()
    app_context._logger = app_context.logger.bind(workflow_id=workflow_id)
    app_instance._context = app_context
    app_instance._task_context = TaskExecutionContext(
        app_context=app_context,
        task_name=task_name,
        heartbeat_controller=NoopHeartbeatController(),
    )
    app_name_token = _running_app_name.set(app_name)
    try:
        return await func(app_instance, *args, **kwargs)
    finally:
        _running_app_name.reset(app_name_token)
        app_instance._task_context = None
        app_instance._context = None
        await _remove_run_scratch_dir((workflow_id, run_id), app_name)


def _tool_timeout_seconds(task_meta: TaskMetadata, mcp_metadata: MCPMetadata) -> float:
    """The bound on one MCP call to *task_meta*, in seconds.

    The task's own bound on one attempt: ``timeout_seconds``, capped by
    ``schedule_to_close_seconds`` when that is lower, resolved exactly as the
    Temporal dispatch path resolves it
    (:func:`~application_sdk.execution.retry.resolve_activity_time_bounds`).
    An MCP call is one attempt, never retried, so the attempt bound is the
    whole bound.

    A ``timeout`` passed to ``@mcp_tool`` can tighten that bound, never loosen
    or remove it: the lower of the two wins, and ``timeout=None`` leaves the
    task's bound in place. A call with no bound would hold its coroutine and
    connections in the handler process for as long as it hangs.
    """
    task_bound, _ = resolve_activity_time_bounds(
        task_meta.timeout_seconds, task_meta.schedule_to_close_seconds
    )
    declared = mcp_metadata.kwargs.get("timeout")
    if declared is None:
        return float(task_bound)
    return min(float(task_bound), float(declared))


def _bind_task_for_mcp(
    app_name: str, tool_name: str, task_meta: Any
) -> Callable[..., Any]:
    """Return an MCP-callable wrapper around an unbound ``@task`` method.

    ``TaskMetadata.func`` is the original *unbound* method, so handing it to
    FastMCP directly leaks ``self`` into the tool's JSON schema and every call
    fails validation. Mirror the Temporal execution path instead: instantiate
    the owning App class per call (``AppRegistry.get(app_name).app_cls()``) and
    invoke the original function against that instance. ``self`` is removed
    from the advertised signature so the schema only carries the task's Input.

    The App class is resolved lazily at call time, not registration time,
    because MCP registration runs during server startup and must not depend on
    AppRegistry population order.
    """
    func = task_meta.func
    signature = inspect.signature(func)
    if "self" not in signature.parameters:
        return func

    @functools.wraps(func)
    async def _invoke(*args: Any, **kwargs: Any) -> Any:
        from application_sdk.app.registry import (  # noqa: PLC0415 — circular: app.registry imports execution-related modules
            AppRegistry,
        )

        app_metadata = AppRegistry.get_instance().get(app_name)
        app_instance = app_metadata.app_cls()
        return await _call_with_bound_context(
            app_instance,
            app_name,
            app_metadata.version,
            task_meta.name,
            _mcp_workflow_id(tool_name),
            func,
            args,
            kwargs,
        )

    _invoke.__signature__ = signature.replace(  # pyright: ignore[reportAttributeAccessIssue]
        parameters=[
            param
            for param_name, param in signature.parameters.items()
            if param_name != "self"
        ]
    )
    return _invoke


class MCPServer:
    """
    MCP Server using FastMCP with FastAPI mounting capability.

    This server automatically discovers activities marked with @mcp_tool
    and creates a FastMCP server that can be mounted on FastAPI.
    """

    def __init__(self, application_name: str, instructions: str | None = None):
        """
        Initialize the MCP server.

        Args:
            application_name (str): Name of the application
            instructions (Optional[str]): Description for the MCP server
        """
        self.application_name = application_name

        self.logger = get_logger(__name__)

        # FastMCP Server. Every tool is wrapped by _guard_tool_errors;
        # mask_error_details is the backstop for a failure outside that
        # wrapper, so fastmcp never answers with an exception's own text.
        self.server = FastMCP(
            name=f"{application_name} MCP",
            instructions=instructions,
            on_duplicate="error",
            mask_error_details=True,
        )

    async def register_tools_from_registry(self, app_name: str) -> None:
        """Discover @mcp_tool-decorated tasks via the v3 TaskRegistry.

        This is the v3 equivalent of ``register_tools()``. Instead of iterating
        ``(WorkflowInterface, ActivitiesInterface)`` pairs, it reads
        ``TaskRegistry`` for the given app and checks each ``TaskMetadata.func``
        for the ``MCP_METADATA_KEY`` attribute set by ``@mcp_tool``.

        Tool calls execute in-process in the server (no Temporal hop), against
        a fresh App instance per call with an app and task context bound —
        matching the Temporal activity execution model (see
        :func:`_call_with_bound_context`). Each call is bounded by the task's
        own timeout (see :func:`_tool_timeout_seconds`): one that outlives it
        is cancelled and answered with a timeout error. ``@task`` retry
        semantics do NOT apply on the MCP path: a call is one attempt.

        Args:
            app_name: The app name used to look up tasks in the registry.
        """
        from application_sdk.app.registry import (  # noqa: PLC0415 — circular: app.registry imports execution-related modules
            TaskRegistry,
        )

        tasks = TaskRegistry.get_instance().get_tasks_for_app(app_name)
        for task_meta in tasks:
            mcp_metadata: MCPMetadata | None = getattr(
                task_meta.func, MCP_METADATA_KEY, None
            )
            if not mcp_metadata:
                self.logger.debug(
                    "No MCP metadata found on task %s, skipping tool registration",
                    task_meta.name,
                )
                continue

            if mcp_metadata.visible:
                # conformance: ignore[L006] one-time startup enumeration over a small, statically-configured tool set; production logs are collected at INFO floor, so DEBUG would delete this from observability
                self.logger.info(
                    "Registering MCP tool %s: %s",
                    mcp_metadata.name,
                    mcp_metadata.description,
                )
                self.server.tool(
                    _guard_tool_errors(
                        mcp_metadata.name,
                        app_name,
                        _bind_task_for_mcp(app_name, mcp_metadata.name, task_meta),
                        _tool_timeout_seconds(task_meta, mcp_metadata),
                    ),
                    name=mcp_metadata.name,
                    description=mcp_metadata.description,
                    **{
                        key: value
                        for key, value in mcp_metadata.kwargs.items()
                        if key != "timeout"
                    },
                )
            else:
                # conformance: ignore[L006] one-time startup enumeration over a small, statically-configured tool set; production logs are collected at INFO floor, so DEBUG would delete this from observability
                self.logger.info(
                    "Tool is marked as not visible, skipping registration: %s",
                    mcp_metadata.name,
                )

        tools = await self.server.list_tools()
        self.logger.info(
            "Registered %d MCP tools from registry: %s",
            len(tools),
            [tool.name for tool in tools],
        )

    async def get_http_app(self) -> StarletteWithLifespan:
        """
        Get the HTTP app for the MCP server.
        """
        return self.server.http_app()
