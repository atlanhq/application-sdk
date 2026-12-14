# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from application_sdk.templates.contracts import ExtractionInput


class AppInputContract(ExtractionInput):
    enable_audit: bool = False
    audit_database: str = ""
    skip_sampling: bool = True
    sample_size: int = 0
    mode: str = "default"
    retention: int = 0
