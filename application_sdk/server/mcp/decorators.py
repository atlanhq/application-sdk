"""
MCP tool decorator for marking activities as MCP tools.

This module provides the @mcp_tool decorator that developers use to mark
activities for automatic exposure via Model Context Protocol.
"""

import inspect
import math
from collections.abc import Callable
from typing import Any

from application_sdk import _deprecation
from application_sdk.constants import MCP_METADATA_KEY
from application_sdk.server.mcp.models import MCPMetadata

__all__ = [
    "mcp_tool",
]

#: ``FastMCP.tool`` parameters the decorator or the server already supplies:
#: the function itself (``self``, ``name_or_fn``) and ``mcp_tool``'s own
#: ``name`` and ``description``. A ``**kwargs`` entry naming one of them would
#: collide with the server's own argument at registration.
_RESERVED_TOOL_KWARGS = frozenset({"self", "name_or_fn", "name", "description"})


def _check_tool_kwargs(
    tool_name: str, func: Callable[..., Any], kwargs: dict[str, Any]
) -> None:
    """Raise at decoration time for a keyword ``FastMCP.tool`` would reject at registration.

    The server passes ``**kwargs`` to ``FastMCP.tool`` inside the handler's
    startup, where an unknown keyword stops the service with a ``TypeError``
    that names neither the tool nor the task. Checking here moves that failure
    to import, with both named.

    Without fastmcp (the ``mcp`` extra) installed the check is skipped: no
    tool can be registered then, so no keyword can fail at registration.
    """
    if not kwargs:
        return
    try:
        from fastmcp import FastMCP  # noqa: PLC0415 — optional `mcp` extra; only needed to validate kwargs
    except ImportError:
        return

    accepted = {
        param_name
        for param_name, param in inspect.signature(FastMCP.tool).parameters.items()
        if param.kind is inspect.Parameter.KEYWORD_ONLY
        and param_name not in _RESERVED_TOOL_KWARGS
    }
    unknown = sorted(set(kwargs) - accepted)
    if unknown:
        raise TypeError(
            f"@mcp_tool on {func.__qualname__} (tool {tool_name!r}): "
            f"FastMCP.tool() does not accept {', '.join(map(repr, unknown))}; "
            f"accepted keywords are {', '.join(sorted(accepted))}"
        )


def _check_tool_timeout(
    tool_name: str, func: Callable[..., Any], kwargs: dict[str, Any]
) -> None:
    """Raise at decoration time for a ``timeout`` that cannot bound a call.

    The server folds ``timeout`` into the task's own bound (the lower of the
    two wins), so it must be ``None`` or a positive, finite number of seconds.
    ``bool`` is an ``int`` subclass and is refused as well.
    """
    if "timeout" not in kwargs:
        return
    timeout = kwargs["timeout"]
    if timeout is None:
        return
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise TypeError(
            f"@mcp_tool on {func.__qualname__} (tool {tool_name!r}): "
            f"timeout={timeout!r} must be a positive number of seconds or None"
        )


def mcp_tool(
    name: str | None = None,
    description: str | None = None,
    visible: bool = True,
    *args: object,
    **kwargs: object,
):
    """
    Decorator to mark functions as MCP tools.

    Use this decorator to mark any function as an MCP tool. You can additionally use the `visible`
    parameter to control whether the tool is visible at runtime or not.

    Function parameters that are Pydantic models will be automatically converted into correct JSON schema
    for the tool specification. This is handled by the underlying FastMCP server implementation.

    Args:
        name(Optional[str]): The name of the tool. Defaults to the function name.
        description(Optional[str]): The description of the tool. Defaults to the function docstring.
        visible(bool): Whether the MCP tool is visible at runtime or not. Defaults to True.
        *args: Deprecated and ignored. ``FastMCP.tool`` takes no extra
            positional arguments, so any passed here made the handler fail
            at startup. Passing one warns; it will be removed in v4.0.0.
        **kwargs: Extra keyword arguments for ``FastMCP.tool`` (for example
            ``tags`` or ``annotations``). Checked against its signature when
            the decorator is applied. ``timeout`` is the exception: the SDK
            enforces it, and it can only tighten the task's own bound
            (``@task`` ``timeout_seconds``, capped by
            ``schedule_to_close_seconds``), never loosen or remove it.

    Raises:
        TypeError: A keyword in ``**kwargs`` is not one ``FastMCP.tool`` accepts,
            or ``timeout`` is not ``None`` or a positive number of seconds.

    Examples:
        >>> @mcp_tool(name="add_numbers", description="Add two numbers", visible=True)
        >>> def add_numbers(self, a: int, b: int) -> int:
        >>>     return a + b


        >>> # Use with Temporal activity decorator
        >>> @activity.defn
        >>> @mcp_tool(name="get_weather", description="Get the weather for a given city")
        >>> async def get_weather(self, city: str) -> str:
        >>>     # ... activity implementation unchanged ...
    """
    if args:
        _deprecation.warn_deprecated(
            "mcp_tool(*args)",
            "keyword arguments, which @mcp_tool passes to FastMCP.tool",
            "4.0.0",
            note=(
                "FastMCP.tool takes no extra positional arguments, so they are "
                "ignored instead of failing the handler's startup"
            ),
        )

    def decorator(f: Callable[..., Any]) -> Callable[..., Any]:
        tool_name = name if name else f.__name__
        _check_tool_kwargs(tool_name, f, kwargs)
        _check_tool_timeout(tool_name, f, kwargs)
        mcp_metadata = MCPMetadata(
            name=tool_name,
            description=description if description else f.__doc__,
            visible=visible,
            kwargs=kwargs,
        )

        setattr(f, MCP_METADATA_KEY, mcp_metadata)

        return f

    return decorator
