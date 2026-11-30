"""Deprecated path to the obstore store constructors: use :mod:`application_sdk._obstore_config`.

They live in :mod:`application_sdk._obstore_config`, which also ships in
``atlan-application-sdk-api`` so the consolidated API host builds its store with
the same code. No SDK module imports them from here any more. Every name that
was importable from here still is, warns on access, and goes away in v4.0.0.

.. deprecated:: 3.61
    Import from :mod:`application_sdk._obstore_config`. Will be removed in
    v4.0.0.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from application_sdk import _deprecation

if TYPE_CHECKING:
    # Type checkers only: binds nothing at runtime, so every access below still
    # goes through ``__getattr__`` and warns. It is also what lets the symbol
    # gate follow each name to its definition, methods included.
    from application_sdk._obstore_config import (
        AzureStoreSettings,
        GCSStoreSettings,
        S3StoreSettings,
        build_azure_store,
        build_gcs_store,
        build_s3_store,
        log_obstore_config,
        logger,
        make_azure_store,
        make_gcs_store,
        make_s3_store,
        obstore_client_options,
        obstore_retry_config,
    )
    from application_sdk.observability.logger_adaptor import get_logger

_MOVED = "the same name, at the module that now owns it"

#: name -> (replacement, why). Served by ``__getattr__`` below (PEP 562).
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "AzureStoreSettings": (
        "application_sdk._obstore_config.AzureStoreSettings",
        _MOVED,
    ),
    "GCSStoreSettings": ("application_sdk._obstore_config.GCSStoreSettings", _MOVED),
    "S3StoreSettings": ("application_sdk._obstore_config.S3StoreSettings", _MOVED),
    "build_azure_store": ("application_sdk._obstore_config.build_azure_store", _MOVED),
    "build_gcs_store": ("application_sdk._obstore_config.build_gcs_store", _MOVED),
    "build_s3_store": ("application_sdk._obstore_config.build_s3_store", _MOVED),
    "log_obstore_config": (
        "application_sdk._obstore_config.log_obstore_config",
        _MOVED,
    ),
    "make_azure_store": (
        "application_sdk._obstore_config.build_azure_store",
        "make_azure_store is itself deprecated where it now lives",
    ),
    "make_gcs_store": (
        "application_sdk._obstore_config.build_gcs_store",
        "make_gcs_store is itself deprecated where it now lives",
    ),
    "make_s3_store": (
        "application_sdk._obstore_config.build_s3_store",
        "make_s3_store is itself deprecated where it now lives",
    ),
    "obstore_client_options": (
        "application_sdk._obstore_config.obstore_client_options",
        _MOVED,
    ),
    "obstore_retry_config": (
        "application_sdk._obstore_config.obstore_retry_config",
        _MOVED,
    ),
    "get_logger": (
        "application_sdk.observability.logger_adaptor.get_logger",
        "this module only imported it",
    ),
    "logger": (
        "a logger of your own from application_sdk.observability.logger_adaptor.get_logger",
        "it is application_sdk._obstore_config's own logger",
    ),
}

#: name -> (defining module, attribute): where ``__getattr__`` fetches each name
#: from, so a patch or an ``isinstance`` check sees the one object, not a copy.
#: The symbol gate reads it too, to follow each name to its definition so a
#: re-exported class keeps its members on this module's surface.
_LAZY: dict[str, tuple[str, str]] = {
    "AzureStoreSettings": ("application_sdk._obstore_config", "AzureStoreSettings"),
    "GCSStoreSettings": ("application_sdk._obstore_config", "GCSStoreSettings"),
    "S3StoreSettings": ("application_sdk._obstore_config", "S3StoreSettings"),
    "build_azure_store": ("application_sdk._obstore_config", "build_azure_store"),
    "build_gcs_store": ("application_sdk._obstore_config", "build_gcs_store"),
    "build_s3_store": ("application_sdk._obstore_config", "build_s3_store"),
    "log_obstore_config": ("application_sdk._obstore_config", "log_obstore_config"),
    "make_azure_store": ("application_sdk._obstore_config", "make_azure_store"),
    "make_gcs_store": ("application_sdk._obstore_config", "make_gcs_store"),
    "make_s3_store": ("application_sdk._obstore_config", "make_s3_store"),
    "obstore_client_options": (
        "application_sdk._obstore_config",
        "obstore_client_options",
    ),
    "obstore_retry_config": ("application_sdk._obstore_config", "obstore_retry_config"),
    "get_logger": ("application_sdk.observability.logger_adaptor", "get_logger"),
    "logger": ("application_sdk._obstore_config", "logger"),
}

#: Kept so ``from <this module> import *`` still binds every name: a star import
#: reads ``__all__`` and resolves each entry through ``__getattr__``, so each
#: warns. A literal, because the symbol gate reads it statically.
__all__ = [
    "AzureStoreSettings",
    "GCSStoreSettings",
    "S3StoreSettings",
    "build_azure_store",
    "build_gcs_store",
    "build_s3_store",
    "get_logger",
    "log_obstore_config",
    "logger",
    "make_azure_store",
    "make_gcs_store",
    "make_s3_store",
    "obstore_client_options",
    "obstore_retry_config",
]

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=_deprecation.lazy_resolver(_LAZY),
)
