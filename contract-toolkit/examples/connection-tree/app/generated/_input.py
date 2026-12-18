# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Annotated

from application_sdk.contracts.types import MaxItems
from application_sdk.templates.contracts import ExtractionInput


class AppInputContract(ExtractionInput):
    connections: str | Annotated[list[str], MaxItems(1000)] = ""
    any_connections: str | Annotated[list[str], MaxItems(1000)] = ""
