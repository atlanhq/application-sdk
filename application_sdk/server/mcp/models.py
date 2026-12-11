from typing import Any

from pydantic import BaseModel

__all__ = [
    "MCPMetadata",
]


class MCPMetadata(BaseModel):
    """What ``@mcp_tool`` records on a task for the MCP server to register.

    ``kwargs`` is passed to ``FastMCP.tool`` as keyword arguments. ``args`` is
    never passed: ``FastMCP.tool`` takes no extra positional arguments, and
    ``@mcp_tool(*args)`` is deprecated and leaves it empty.
    """

    name: str
    description: str | None
    visible: bool
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = {}
