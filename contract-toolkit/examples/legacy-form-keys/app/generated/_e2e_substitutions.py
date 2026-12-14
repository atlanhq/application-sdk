# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.testing.e2e.substitutions import SQLMustacheSubstitutions
from pydantic import Field


class LegacyFormKeysMustacheSubstitutions(SQLMustacheSubstitutions):
    name_regex: str = Field(default="", alias="{{name-regex}}")
    asset_types: list[str] = Field(default_factory=list, alias="{{asset-types}}")
