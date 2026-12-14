# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Any, ClassVar

import orjson
from application_sdk.contracts.base import Input
from application_sdk.contracts.types import ConnectionRef
from application_sdk.credentials.ingress import normalize_agent_json
from application_sdk.credentials.ref import CredentialRef
from application_sdk.credentials.spec import AgentCredentialSpec
from application_sdk.observability.logger_adaptor import get_logger
from pydantic import field_validator

logger = get_logger(__name__)


class TopicsAppInputContract(Input):
    _config_hash_exclude: ClassVar[set[str]] = {
        "output_dir",
        "checkpoint_dir",
        "load_to_atlan",
        "publish_dry_run",
    }

    extraction_method: str = "direct"
    credential_guid: str = ""
    agent_json: AgentCredentialSpec | None = None
    connection: ConnectionRef | None = None
    include_filter: str = ""
    """Regex of topic names to include. Empty includes every topic."""
    exclude_filter: str = ""
    """Regex of topic names to skip. Takes priority over the include regex."""

    @field_validator("connection", mode="before")
    @classmethod
    def _coerce_json_object_strings(cls, value: Any) -> Any:
        if value is None or isinstance(value, dict):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return {}
            try:
                parsed = orjson.loads(stripped)
            except orjson.JSONDecodeError:
                logger.debug(
                    "Coercion input was not valid JSON; passing the raw "
                    "string through for downstream validation."
                )
                return value
            if isinstance(parsed, dict):
                return parsed
        return value

    @field_validator("agent_json", mode="before")
    @classmethod
    def _normalize_agent_json(cls, value: Any) -> Any:
        return normalize_agent_json(value)

    topics_credential: CredentialRef | None = None
    output_dir: str = ""
    """Directory for output JSONL files."""
    checkpoint_dir: str = ""
    """Directory for checkpoint database. If provided, enables incremental extraction."""
    load_to_atlan: bool = True
    """If True, load extracted metadata to Atlan via publish-app."""
    publish_dry_run: bool = False
    """When True, skip the Atlas publish step (executor_enabled=False)."""


AppInputContract = TopicsAppInputContract
