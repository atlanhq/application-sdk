# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class AssetSelectionMustacheSubstitutions(MustacheSubstitutions):
    extraction_method: Literal["direct", "agent"] = Field(
        default="direct",
        alias="{{extraction-method}}",
    )
    extract_strategy: Literal["information-schema", "account-usage"] = Field(
        default="information-schema",
        alias="{{extract-strategy}}",
    )
    include_filter: str = Field(default="", alias="{{include-filter}}")
    exclude_filter: str = Field(default="", alias="{{exclude-filter}}")
    database_include_regex: str = Field(default="", alias="{{database-include-regex}}")
    database_exclude_regex: str = Field(default="", alias="{{database-exclude-regex}}")
    enable_sync: bool = Field(default=False, alias="{{enable-sync}}")
    audit_database: str = Field(default="", alias="{{audit-database}}")
    scope_asset_type_is_one_of: str = Field(
        default="",
        alias="{{scope-asset-type-is-one-of}}",
    )
    scope_qualified_name_starts_with: str = Field(
        default="",
        alias="{{scope-qualified-name-starts-with}}",
    )
    scope_guid_is_one_of: str = Field(default="", alias="{{scope-guid-is-one-of}}")
