# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput


class LineageAppInputContract(ExtractionInput):
    target: str = ""
    """What to trace lineage for."""


AppInputContract = LineageAppInputContract
