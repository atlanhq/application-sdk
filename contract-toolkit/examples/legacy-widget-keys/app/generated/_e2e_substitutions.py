# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.testing.e2e.substitutions import SQLMustacheSubstitutions
from pydantic import Field


class LegacyWidgetKeysMustacheSubstitutions(SQLMustacheSubstitutions):
    api_credential_guid: str = Field(default="", alias="{{api-credential-guid}}")
