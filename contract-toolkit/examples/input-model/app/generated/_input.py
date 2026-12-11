# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: pkl eval -m . contract/app.pkl
from __future__ import annotations

from typing import Annotated, Any

import orjson
from application_sdk.contracts.base import Input
from application_sdk.contracts.types import MaxItems
from application_sdk.observability.logger_adaptor import get_logger
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

logger = get_logger(__name__)


class Variable(BaseModel):
    """One variable's value."""

    model_config = ConfigDict(extra="ignore")

    value: str | int | bool | Annotated[list[str | int], MaxItems(1000)] | None = None
    type: str = ""


class AppInputContract(Input):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    report_id: str = Field(
        default="",
        pattern="^([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})?$",
    )
    """GUID of the report to run."""
    recipients: Annotated[list[str], MaxItems(100)] = Field(
        default_factory=list, max_length=100
    )
    """Email addresses that receive the report."""
    variables: Annotated[dict[str, Variable], MaxItems(100)] = Field(
        default_factory=dict
    )
    """JSON object of variable name to {"value", "type"}."""
    output_format: str = "csv"
    schedule_id: str
    run_count: int = Field(default=0, ge=0)
    user_id: str = Field(default="", alias="user-id")
    """The schedule owner's user id; the scheduler sets it."""

    @field_validator("variables", mode="before")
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

    @field_validator("recipients", mode="before")
    @classmethod
    def _coerce_json_array_strings(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            return []
        try:
            parsed = orjson.loads(stripped)
        except orjson.JSONDecodeError:
            logger.debug(
                "Coercion input was not valid JSON; passing the raw "
                "string through for downstream validation."
            )
            return value
        if isinstance(parsed, list):
            return parsed
        return value

    @field_validator("output_format", "run_count", mode="before")
    @classmethod
    def _blank_is_default(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None or value == "":
            return cls.model_fields[info.field_name or ""].get_default(
                call_default_factory=True
            )
        return value
