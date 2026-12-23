# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Annotated, Any, ClassVar

import msgspec
from application_sdk.contracts.types import FileReference, MaxItems
from application_sdk.credentials.ref import CredentialRef
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.templates.contracts import ExtractionInput
from pydantic import Field, field_validator

logger = get_logger(__name__)


class AppInputContract(ExtractionInput):
    _config_hash_exclude: ClassVar[set[str]] = {
        "output_dir",
        "checkpoint_dir",
        "load_to_atlan",
        "publish_dry_run",
    }

    output_format: str = "parquet"
    """Format for extracted metadata files."""
    max_results: int = 500
    """Cap on assets returned per schema."""
    enable_lineage: bool = False
    """Parse query history for column-level lineage."""
    load_to_atlan: bool = True
    """Publish extracted assets; uncheck for a dry run."""
    log_level: str = "INFO"
    """Verbosity for the extraction run."""
    asset_types: Annotated[list[str], MaxItems(1000)] = Field(default_factory=list)
    """Which asset kinds to ingest; leave as-is to ingest all three."""
    tag_keys: Annotated[list[str], MaxItems(1000)] = Field(default_factory=list)
    """Source tag keys to sync; leave empty to sync none."""
    lineage_depth: int = 3
    """How many hops of upstream lineage to resolve (required when lineage is on)."""
    table_prefix: str = ""
    """Only extract tables whose name starts with this prefix."""
    custom_attributes: str = ""
    """Extra attributes to attach to every asset, as a JSON object."""
    modified_since: int = 0
    """Only extract assets modified on or after this date."""
    mapping_file: FileReference | None = None
    """Optional CSV that maps source owners to Atlan users."""
    legacy_timeout: int = Field(
        default=60,
        deprecated="Use the standard pipeline timeout configuration instead.",
    )
    """Deprecated: use the standard pipeline timeout instead."""
    old_batch_mode: bool = Field(
        default=False, deprecated=True, json_schema_extra={"x-lifecycle": "sunset"}
    )
    """Sunset: no longer consumed by the extractor."""
    schemas: Annotated[dict[str, str], MaxItems(1000)] = Field(default_factory=dict)
    enable_dsn_mapping: str = "false"
    dsn_mapping: Annotated[dict[str, str], MaxItems(1000)] = Field(default_factory=dict)
    preflight_check: str = ""

    @field_validator("schemas", mode="before")
    @classmethod
    def _coerce_json_object_strings(cls, value: Any) -> Any:
        if value is None or isinstance(value, dict):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return {}
            try:
                parsed = msgspec.json.decode(stripped)
            except msgspec.DecodeError:
                logger.debug(
                    "Coercion input was not valid JSON; passing the raw "
                    "string through for downstream validation."
                )
                return value
            if isinstance(parsed, dict):
                return parsed
        return value

    @field_validator("dsn_mapping", mode="before")
    @classmethod
    def _coerce_string_maps(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            return {}
        try:
            parsed = msgspec.json.decode(stripped)
        except msgspec.DecodeError:
            logger.debug(
                "String-map input was not valid JSON; using an empty map.",
                exc_info=True,
            )
            return {}
        if isinstance(parsed, dict):
            return parsed
        logger.debug("String-map input was not a JSON object; using an empty map.")
        return {}

    full_featured_credential: CredentialRef | None = None
    output_dir: str = ""
    """Directory for output JSONL files."""
    checkpoint_dir: str = ""
    """Directory for checkpoint database. If provided, enables incremental extraction."""
    publish_dry_run: bool = False
    """When True, skip the Atlas publish step (executor_enabled=False)."""
