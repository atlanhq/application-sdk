# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput


class PolicySyncAppInputContract(ExtractionInput):
    policy_guid: str = ""
    """The policy to sync."""
    batch_size: int = 100
    """Assets linked per request."""


AppInputContract = PolicySyncAppInputContract
