# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
# pyright: reportIncompatibleVariableOverride=false
from __future__ import annotations

from typing import Any

from application_sdk.templates.contracts import ExtractionInput, FilterTree
from pydantic import Field, field_validator


class AppInputContract(ExtractionInput):
    include_filter: FilterTree = Field(default_factory=dict)
    exclude_filter: FilterTree = Field(default_factory=dict)
    sql_warehouse: FilterTree = Field(default_factory=dict)

    @field_validator("sql_warehouse", mode="before")
    @classmethod
    def _read_stringified_default_as_empty(cls, value: Any) -> Any:
        # The setup form once submitted an untouched apitree's object default
        # as "[object Object]"; saved workflows still carry it.
        if isinstance(value, str) and value.strip() == "[object Object]":
            return {}
        return value
