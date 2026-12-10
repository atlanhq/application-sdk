# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class PolicySyncMustacheSubstitutions(MustacheSubstitutions):
    policy_guid: str = Field(default="", alias="{{policy-guid}}")
    batch_size: int = Field(default=100, alias="{{batch-size}}")
