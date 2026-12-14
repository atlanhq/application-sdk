# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput, OpaqueJson
from pydantic import Field


class AppInputContract(ExtractionInput):
    projects_include_filter: OpaqueJson = Field(default_factory=dict)
    include_workspaces: OpaqueJson = Field(default_factory=dict)
