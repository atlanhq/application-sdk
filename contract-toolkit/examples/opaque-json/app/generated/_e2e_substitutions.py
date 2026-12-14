# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Any, Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class OpaqueJsonMustacheSubstitutions(MustacheSubstitutions):
    projects_include_filter: dict[str, Any] | None = Field(
        default=None,
        alias="{{projects-include-filter}}",
    )
    include_workspaces: dict[str, Any] | None = Field(
        default=None,
        alias="{{include-workspaces}}",
    )
    extraction_method: Literal["direct", "agent"] = Field(
        default="direct",
        alias="{{extraction-method}}",
    )
