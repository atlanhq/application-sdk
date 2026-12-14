# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.contracts.base import Input
from application_sdk.credentials.ref import CredentialRef


class ReconcileAppInputContract(Input):
    reconcile_credential: CredentialRef | None = None


AppInputContract = ReconcileAppInputContract
