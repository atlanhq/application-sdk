# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class HideWhenMustacheSubstitutions(MustacheSubstitutions):
    extract_strategy: Literal["system-tables", "rest-api", "jdbc"] = Field(
        default="system-tables",
        alias="{{extract-strategy}}",
    )
    advanced_config_strategy: Literal["default", "custom"] = Field(
        default="default",
        alias="{{advanced-config-strategy}}",
    )
    enable_tags: Literal["false", "true"] = Field(
        default="false",
        alias="{{enable-tags}}",
    )
    enable_dashboards: bool = Field(default=False, alias="{{enable-dashboards}}")
    source_schema_pattern: str = Field(default="", alias="{{source-schema-pattern}}")
    use_source_filtering: Literal["false", "true"] = Field(
        default="false",
        alias="{{use-source-filtering}}",
    )
