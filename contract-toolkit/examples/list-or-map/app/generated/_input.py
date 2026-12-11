# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Annotated, Any, ClassVar

import orjson
from application_sdk.contracts.types import MaxItems, TreeSelection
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

    include_workspaces: (
        Annotated[list[str], MaxItems(1000)]
        | Annotated[
            dict[str, Annotated[list[str], MaxItems(1000)] | TreeSelection],
            MaxItems(1000),
        ]
    ) = Field(default_factory=dict)
    """Workspaces to include."""
    exclude_workspaces: (
        Annotated[list[str], MaxItems(1000)]
        | Annotated[
            dict[str, Annotated[list[str], MaxItems(1000)] | TreeSelection],
            MaxItems(1000),
        ]
    ) = Field(default_factory=dict)

    @field_validator("include_workspaces", "exclude_workspaces", mode="before")
    @classmethod
    def _coerce_list_or_map(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            return {}
        try:
            parsed = orjson.loads(stripped)
        except orjson.JSONDecodeError:
            logger.debug(
                "List-or-map input was not valid JSON; passing the raw "
                "string through for downstream validation."
            )
            return value
        if isinstance(parsed, (dict, list)):
            return parsed
        return value

    list_or_map_credential: CredentialRef | None = None
    output_dir: str = ""
    """Directory for output JSONL files."""
    checkpoint_dir: str = ""
    """Directory for checkpoint database. If provided, enables incremental extraction."""
    load_to_atlan: bool = True
    """If True, load extracted metadata to Atlan via publish-app."""
    publish_dry_run: bool = False
    """When True, skip the Atlas publish step (executor_enabled=False)."""
