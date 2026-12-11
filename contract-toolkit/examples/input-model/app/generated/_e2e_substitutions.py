# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class InputModelMustacheSubstitutions(MustacheSubstitutions):
    report_id: str = Field(default="", alias="{{report_id}}")
    recipients: list[str] = Field(default_factory=list, alias="{{recipients}}")
    variables: str = Field(default="{}", alias="{{variables}}")
    output_format: Literal["csv"] = Field(default="csv", alias="{{output_format}}")
