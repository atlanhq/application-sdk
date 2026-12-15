# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput


class UsageStatsAppInputContract(ExtractionInput):
    lookback_days: int = 30
    """Number of days of usage to read."""


AppInputContract = UsageStatsAppInputContract
