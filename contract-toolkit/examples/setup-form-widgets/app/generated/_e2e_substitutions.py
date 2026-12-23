# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Any, Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class SetupFormWidgetsMustacheSubstitutions(MustacheSubstitutions):
    extraction_method: Literal["direct", "agent"] = Field(
        default="direct",
        alias="{{extraction-method}}",
    )
    preflight_check: str = Field(default="", alias="{{preflight-check}}")
    include_filter: dict[str, Any] | None = Field(
        default=None,
        alias="{{include-filter}}",
    )
    exclude_filter: dict[str, Any] | None = Field(
        default=None,
        alias="{{exclude-filter}}",
    )
    catalog_include_regex: str = Field(default="", alias="{{catalog-include-regex}}")
    include_schema_regex: str = Field(default="", alias="{{include-schema-regex}}")
    temp_table_regex: str = Field(default="", alias="{{temp-table-regex}}")
    exclude_users: list[str] = Field(default_factory=list, alias="{{exclude-users}}")
    enable_sync: bool = Field(default=False, alias="{{enable-sync}}")
    sync_asset_type_is_one_of: list[str] = Field(
        default_factory=list,
        alias="{{sync-asset-type-is-one-of}}",
    )
    sync_qualified_name_starts_with: str = Field(
        default="",
        alias="{{sync-qualified-name-starts-with}}",
    )
    sync_guid_is_one_of: str = Field(default="", alias="{{sync-guid-is-one-of}}")
    sync_audit_database: str = Field(default="", alias="{{sync-audit-database}}")
