# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Any, Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class AgentE2eMustacheSubstitutions(MustacheSubstitutions):
    extraction_method: Literal["direct", "agent"] = Field(
        default="direct",
        alias="{{extraction-method}}",
    )
    agent_json: dict[str, Any] | None = Field(default=None, alias="{{agent-json}}")
    preflight_check: str = Field(default="", alias="{{preflight-check}}")
