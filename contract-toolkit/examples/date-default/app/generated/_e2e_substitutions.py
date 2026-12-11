# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class DateDefaultMustacheSubstitutions(MustacheSubstitutions):
    created_after: int = Field(default=0, alias="{{created_after}}")
    modified_after: int = Field(default=1700000000, alias="{{modified_after}}")
    updated_before: int = Field(default=0, alias="{{updated_before}}")
