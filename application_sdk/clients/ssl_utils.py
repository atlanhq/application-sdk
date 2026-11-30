"""Deprecated path to the SSL helpers: use :mod:`application_sdk.common.ssl_utils`.

The helpers moved so the API host can use them without loading this package's
``__init__`` (the SQL client). Every name that was importable from here still
is, and each one except the two below warns on access and goes away in
v4.0.0. Patch ``application_sdk.common.ssl_utils`` to change what they read.

``get_ssl_context`` and ``create_ssl_context_with_custom_certs`` stay plain,
undeprecated re-exports: :mod:`application_sdk.clients` exports both, and B001
matches a deprecated name in a submodule against imports from its parent
package, so deprecating them here would flag the canonical
``from application_sdk.clients import get_ssl_context``.

.. deprecated:: 3.61
    Import from :mod:`application_sdk.common.ssl_utils`. The deprecated names
    will be removed in v4.0.0.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from application_sdk import _deprecation
from application_sdk.common.ssl_utils import (
    create_ssl_context_with_custom_certs as create_ssl_context_with_custom_certs,
)
from application_sdk.common.ssl_utils import get_ssl_context as get_ssl_context

if TYPE_CHECKING:
    # Type checkers only: binds nothing at runtime, so every access below still
    # goes through ``__getattr__`` and warns.
    from application_sdk._logging import get_logger
    from application_sdk.common.ssl_utils import (
        CERT_FILE_EXTENSIONS,
        SSL_CERT_DIR,
        get_certificate_files,
        get_custom_ca_cert_bytes,
        get_ssl_cert_dir,
        logger,
    )

_MOVED = "the same name, at the module that now owns it"

#: name -> (replacement, why). Served by ``__getattr__`` below (PEP 562).
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "CERT_FILE_EXTENSIONS": (
        "application_sdk.common.ssl_utils.CERT_FILE_EXTENSIONS",
        _MOVED,
    ),
    "SSL_CERT_DIR": ("application_sdk.common.ssl_utils.SSL_CERT_DIR", _MOVED),
    "get_certificate_files": (
        "application_sdk.common.ssl_utils.get_certificate_files",
        _MOVED,
    ),
    "get_custom_ca_cert_bytes": (
        "application_sdk.common.ssl_utils.get_custom_ca_cert_bytes",
        _MOVED,
    ),
    "get_ssl_cert_dir": ("application_sdk.common.ssl_utils.get_ssl_cert_dir", _MOVED),
    "get_logger": (
        "application_sdk.observability.logger_adaptor.get_logger",
        "this module only imported it",
    ),
    "logger": (
        "a logger of your own from application_sdk.observability.logger_adaptor.get_logger",
        "it is application_sdk.common.ssl_utils's own logger",
    ),
}

#: name -> (defining module, attribute): where ``__getattr__`` fetches each name
#: from, so a patch or an identity check sees the one object, not a copy. The
#: symbol gate reads it too, to follow each name to its definition.
_LAZY: dict[str, tuple[str, str]] = {
    "CERT_FILE_EXTENSIONS": (
        "application_sdk.common.ssl_utils",
        "CERT_FILE_EXTENSIONS",
    ),
    "SSL_CERT_DIR": ("application_sdk.common.ssl_utils", "SSL_CERT_DIR"),
    "get_certificate_files": (
        "application_sdk.common.ssl_utils",
        "get_certificate_files",
    ),
    "get_custom_ca_cert_bytes": (
        "application_sdk.common.ssl_utils",
        "get_custom_ca_cert_bytes",
    ),
    "get_ssl_cert_dir": ("application_sdk.common.ssl_utils", "get_ssl_cert_dir"),
    "get_logger": ("application_sdk._logging", "get_logger"),
    "logger": ("application_sdk.common.ssl_utils", "logger"),
}

#: Kept so ``from <this module> import *`` still binds every name: a star import
#: reads ``__all__`` and resolves each deprecated entry through ``__getattr__``,
#: so those warn. A literal, because the symbol gate reads it statically.
__all__ = [
    "CERT_FILE_EXTENSIONS",
    "SSL_CERT_DIR",
    "create_ssl_context_with_custom_certs",
    "get_certificate_files",
    "get_custom_ca_cert_bytes",
    "get_logger",
    "get_ssl_cert_dir",
    "get_ssl_context",
    "logger",
]

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=_deprecation.lazy_resolver(_LAZY),
)
