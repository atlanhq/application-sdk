# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Any

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class FilterTreeMustacheSubstitutions(MustacheSubstitutions):
    include_filter: str = Field(default="{}", alias="{{include-filter}}")
    exclude_filter: str = Field(default="{}", alias="{{exclude-filter}}")
    sql_warehouse: dict[str, Any] | None = Field(
        default=None,
        alias="{{sql-warehouse}}",
    )
