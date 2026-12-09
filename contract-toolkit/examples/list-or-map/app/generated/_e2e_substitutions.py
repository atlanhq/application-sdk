# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Any

from application_sdk.testing.e2e.substitutions import SQLMustacheSubstitutions
from pydantic import Field


class ListOrMapMustacheSubstitutions(SQLMustacheSubstitutions):
    include_workspaces: dict[str, Any] | None = Field(
        default=None,
        alias="{{include-workspaces}}",
    )
    exclude_workspaces: dict[str, Any] | None = Field(
        default=None,
        alias="{{exclude-workspaces}}",
    )
