# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput


class AuditAppInputContract(ExtractionInput):
    lookback_days: int = 7
    """How many days of changes to audit."""


AppInputContract = AuditAppInputContract
