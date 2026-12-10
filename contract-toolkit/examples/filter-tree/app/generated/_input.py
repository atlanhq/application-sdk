# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
# pyright: reportIncompatibleVariableOverride=false
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput, FilterTree
from pydantic import Field


class AppInputContract(ExtractionInput):
    include_filter: FilterTree = Field(default_factory=dict)
    exclude_filter: FilterTree = Field(default_factory=dict)
    sql_warehouse: FilterTree = Field(default_factory=dict)
