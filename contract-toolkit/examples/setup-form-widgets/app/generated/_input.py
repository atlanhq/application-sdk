# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from application_sdk.contracts.types import MaxItems
from application_sdk.templates.contracts import ExtractionInput
from pydantic import Field


class AppInputContract(ExtractionInput):
    _config_hash_exclude: ClassVar[set[str]] = {
        "output_dir",
        "checkpoint_dir",
        "load_to_atlan",
        "publish_dry_run",
    }

    preflight_check: str = ""
    catalog_include_regex: str = ""
    include_schema_regex: str = ""
    exclude_users: Annotated[list[str], MaxItems(1000)] | str = Field(
        default_factory=list
    )
    enable_sync: bool = False
    sync_asset_type_is_one_of: Annotated[list[str], MaxItems(1000)] | Literal[""] = (
        Field(default_factory=list)
    )
    sync_qualified_name_starts_with: str = ""
    sync_guid_is_one_of: str = ""
    sync_audit_database: str = ""
    output_dir: str = ""
    """Directory for output JSONL files."""
    checkpoint_dir: str = ""
    """Directory for checkpoint database. If provided, enables incremental extraction."""
    load_to_atlan: bool = True
    """If True, load extracted metadata to Atlan via publish-app."""
    publish_dry_run: bool = False
    """When True, skip the Atlas publish step (executor_enabled=False)."""
