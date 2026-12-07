"""``get_logger`` for app code that the consolidated API host also imports.

An app file the hosted handler imports (a shared client, say) also runs on the
worker. Its usual import, ``application_sdk.observability.logger_adaptor``,
does not exist on the host. This path is the same function there: the SDK's
structured logger with the full SDK installed, stdlib logging without it.

:func:`lazy_logger` (SDK-internal, not in ``__all__``) is the same lookup
deferred to first use, for an SDK module that cannot call ``get_logger`` at
import time because the logger's own import chain reaches back into it.
"""

from __future__ import annotations

import functools
from collections.abc import Callable

from application_sdk._logging import SdkLogger, get_logger

__all__ = ["get_logger"]


def lazy_logger(name: str) -> Callable[[], SdkLogger]:
    """A getter that looks the logger for ``name`` up on its first call.

    For modules on the observability -> storage import path (a module-level
    ``get_logger`` there would import the logger adaptor before it has
    finished loading). Bind it at module scope and call it at each log site::

        _log = lazy_logger(__name__)
        ...
        _log().info("Uploaded key=%s", key)

    Args:
        name: Logger name, usually ``__name__``.

    Returns:
        A zero-argument callable returning the same logger on every call.
    """

    @functools.cache
    def _get() -> SdkLogger:
        return get_logger(name)

    return _get
