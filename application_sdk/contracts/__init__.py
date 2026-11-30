"""Contracts module - typed Input/Output base classes for Apps and tasks.

Provides the foundation for schema-driven contracts between Apps, tasks,
and their callers. Using these base classes ensures:
1. Type safety - All inputs/outputs are typed Pydantic models
2. Payload safety - Validated against Temporal's 2MB payload limit
3. Serialization - Works seamlessly with Temporal's pydantic_data_converter
4. Backwards compatibility - Add new fields with defaults
"""

from typing import TYPE_CHECKING, Any

from application_sdk._install import lazy_getattr
from application_sdk.contracts.base import (
    ContractDeclarationError,
    ContractMetadata,
    ContractValidationError,
    HeartbeatDetails,
    Input,
    InputContract,
    Output,
    OutputContract,
    PayloadSafetyError,
    PublishInputMixin,
    Record,
    SerializableEnum,
    get_contract_fields,
    has_default,
    is_backwards_compatible,
    validate_is_contract,
    validate_payload_safety,
)

if TYPE_CHECKING:
    from application_sdk.contracts.storage import (
        DeclaredFile,
        DownloadInput,
        DownloadOutput,
        UploadInput,
        UploadOutput,
        UploadRefsInput,
        UploadRefsOutput,
        VerifyRefsInput,
        VerifyRefsOutput,
    )
    from application_sdk.contracts.types import (
        CONNECTION_QN_MIN_SEGMENTS,
        AssetArtifact,
        BoundedDict,
        BoundedList,
        ConnectionRef,
        FileReference,
        GitReference,
        JsonScalar,
        Lazy,
        MaxItems,
        StorageTier,
        StoreTarget,
        TreeSelection,
        asset_artifact_fields,
        asset_artifact_marker,
        connection_qualified_name_defect,
    )

#: Worker-side names: imported on first access, so the api distribution
#: (which ships this ``__init__`` without them) imports cleanly.
_LAZY: dict[str, tuple[str, str]] = {
    "CONNECTION_QN_MIN_SEGMENTS": (
        "application_sdk.contracts.types",
        "CONNECTION_QN_MIN_SEGMENTS",
    ),
    "TreeSelection": ("application_sdk.contracts.types", "TreeSelection"),
    "connection_qualified_name_defect": (
        "application_sdk.contracts.types",
        "connection_qualified_name_defect",
    ),
    "AssetArtifact": ("application_sdk.contracts.types", "AssetArtifact"),
    "BoundedDict": ("application_sdk.contracts.types", "BoundedDict"),
    "BoundedList": ("application_sdk.contracts.types", "BoundedList"),
    "ConnectionRef": ("application_sdk.contracts.types", "ConnectionRef"),
    "DeclaredFile": ("application_sdk.contracts.storage", "DeclaredFile"),
    "DownloadInput": ("application_sdk.contracts.storage", "DownloadInput"),
    "DownloadOutput": ("application_sdk.contracts.storage", "DownloadOutput"),
    "FileReference": ("application_sdk.contracts.types", "FileReference"),
    "GitReference": ("application_sdk.contracts.types", "GitReference"),
    "JsonScalar": ("application_sdk.contracts.types", "JsonScalar"),
    "Lazy": ("application_sdk.contracts.types", "Lazy"),
    "MaxItems": ("application_sdk.contracts.types", "MaxItems"),
    "StorageTier": ("application_sdk.contracts.types", "StorageTier"),
    "StoreTarget": ("application_sdk.contracts.types", "StoreTarget"),
    "UploadInput": ("application_sdk.contracts.storage", "UploadInput"),
    "UploadOutput": ("application_sdk.contracts.storage", "UploadOutput"),
    "UploadRefsInput": ("application_sdk.contracts.storage", "UploadRefsInput"),
    "UploadRefsOutput": ("application_sdk.contracts.storage", "UploadRefsOutput"),
    "VerifyRefsInput": ("application_sdk.contracts.storage", "VerifyRefsInput"),
    "VerifyRefsOutput": ("application_sdk.contracts.storage", "VerifyRefsOutput"),
    "asset_artifact_fields": (
        "application_sdk.contracts.types",
        "asset_artifact_fields",
    ),
    "asset_artifact_marker": (
        "application_sdk.contracts.types",
        "asset_artifact_marker",
    ),
}

__all__ = [
    "CONNECTION_QN_MIN_SEGMENTS",
    "AssetArtifact",
    "BoundedDict",
    "BoundedList",
    "ConnectionRef",
    "ContractMetadata",
    "DeclaredFile",
    "ContractDeclarationError",
    "ContractValidationError",
    "DownloadInput",
    "DownloadOutput",
    "FileReference",
    "GitReference",
    "JsonScalar",
    "HeartbeatDetails",
    "Input",
    "InputContract",
    "Lazy",
    "MaxItems",
    "Output",
    "OutputContract",
    "PayloadSafetyError",
    "PublishInputMixin",
    "Record",
    "SerializableEnum",
    "StorageTier",
    "StoreTarget",
    "TreeSelection",
    "UploadInput",
    "UploadOutput",
    "UploadRefsInput",
    "UploadRefsOutput",
    "VerifyRefsInput",
    "VerifyRefsOutput",
    "asset_artifact_fields",
    "asset_artifact_marker",
    "connection_qualified_name_defect",
    "get_contract_fields",
    "has_default",
    "is_backwards_compatible",
    "validate_is_contract",
    "validate_payload_safety",
]


#: The submodules this package imported eagerly before it went lazy: still
#: attributes of the package on first access, as they always were.
_EAGER_SUBMODULES = frozenset({"events", "storage", "types", "types_errors"})


def __getattr__(name: str) -> Any:
    return lazy_getattr(__name__, name, _LAZY, globals(), _EAGER_SUBMODULES)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY) | _EAGER_SUBMODULES)
