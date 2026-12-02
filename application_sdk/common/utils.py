"""Common utilities.

Most functions previously in this module have been moved to more logical homes:

- SQL filter pipeline → ``common.sql_filters``
- Credential parsing → ``credentials.utils``
- CPU/threading → ``common.concurrency``
"""

from application_sdk import _deprecation
from application_sdk._logging import get_logger
from application_sdk.credentials.utils import (  # defined there, beside the private-directory lifecycle it downloads into
    download_file_from_upload_response,
)

__all__ = [
    "download_file_from_upload_response",
]


logger = get_logger(__name__)


#: name -> (replacement, why). Served by __getattr__ below (PEP 562).
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "FileUploadResponse": (
        "application_sdk.handler.contracts.FileUploadResponse",
        "this module only ever re-exported the v2 "
        "application_sdk.server.fastapi.models.FileUploadResponse, which is "
        "itself deprecated",
    ),
}


def _deprecated_constant_value(name: str) -> object:
    if name == "FileUploadResponse":
        # Lazy: this module sits on the workflow-sandbox import chain
        # (credentials → here) and must not pull the v2 server models in.
        from application_sdk.server.fastapi.models import (  # noqa: PLC0415
            FileUploadResponse,
        )

        return FileUploadResponse
    raise AssertionError(name)


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=_deprecated_constant_value,
)
