# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Literal

from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from pydantic import Field


class EventTileMustacheSubstitutions(MustacheSubstitutions):
    airflow_version: Literal[">=2.5.0 and <2.7.0", ">=2.7.0"] = Field(
        default=">=2.7.0",
        alias="{{airflow-version}}",
    )
