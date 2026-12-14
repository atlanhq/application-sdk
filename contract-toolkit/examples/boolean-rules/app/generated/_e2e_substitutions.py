# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class BooleanRulesMustacheSubstitutions(MustacheSubstitutions):
    enable_audit: bool = Field(default=False, alias="{{enable-audit}}")
    audit_database: str = Field(default="", alias="{{audit-database}}")
    skip_sampling: bool = Field(default=True, alias="{{skip-sampling}}")
    sample_size: int = Field(default=0, alias="{{sample-size}}")
    mode: Literal["default", "custom"] = Field(default="default", alias="{{mode}}")
    retention: int = Field(default=0, alias="{{retention}}")
