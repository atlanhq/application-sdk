from typing import Any

from pydantic import BaseModel

__all__ = [
    "MCPMetadata",
]


class MCPMetadata(BaseModel):
    name: str
    description: str | None
    visible: bool
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = {}
