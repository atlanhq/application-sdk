"""Common utilities.

Most functions previously in this module have been moved to more logical homes:

- SQL filter pipeline → ``common.sql_filters``
- Credential parsing → ``credentials.utils``
- CPU/threading → ``common.concurrency``
"""

import orjson
from pydantic import BaseModel

from application_sdk import _deprecation
from application_sdk._context_errors import ObjectStoreNotConfiguredError
from application_sdk._install import worker_only_missing
from application_sdk._logging import get_logger

__all__ = [
    "download_file_from_upload_response",
]


logger = get_logger(__name__)


async def download_file_from_upload_response(
    response: dict | str | BaseModel,
) -> str:
    """Download a file that was uploaded via the /file endpoint.

    Takes the upload response returned by the file upload endpoint (or its
    dict/JSON representation) and downloads the file for processing in
    workflows or activities.

    The file is named after the last segment of the upload key
    (``<id>.<ext>``) and lands in an owner-only (0700) directory. Inside a
    task, that directory is the run's own for this upload: every attempt of
    the run gets the same path, so a retry resumes an interrupted download,
    and ``cleanup_files`` removes it when the run completes. Inside a handler
    call, the directory is unique to the call and removed when the handler
    returns. Anywhere else (a script) it is unique to the call and the caller
    removes it. Use the file within that scope; do not hand the path to a
    later run.

    Args:
        response: The upload response containing the object store key. Can be
            a dict, a JSON string, or any pydantic model with a ``key`` field —
            :class:`application_sdk.handler.contracts.FileUploadResponse` (what
            the handler's ``POST /workflows/v1/file`` returns) or the deprecated
            ``application_sdk.server.fastapi.models.FileUploadResponse``.

    Returns:
        The local file path where the file was downloaded,
        ``<private dir>/<last segment of key>``.

    Raises:
        ValueError: If the input is a string that isn't valid JSON, or if
            the ``key`` field is missing from the response.
    """
    key = _upload_response_key(response)
    from application_sdk.credentials.utils import (  # noqa: PLC0415 — circular: credentials.utils imports this module
        _download_upload_for_caller,
    )

    # Not os.path.join(TEMPORARY_PATH, key): no run's cleanup reached that
    # shared path, and a key with dot segments could leave TEMPORARY_PATH
    # (FND-5624, the gap FND-5453 left).
    return await _download_upload_for_caller(key)


def _upload_response_key(response: dict | str | BaseModel) -> str:
    """The object-store key in an upload response, validated.

    Raises:
        JsonParseError: *response* is a string that isn't valid JSON.
        ResponseKeyMissingError: The response has no (or an empty) ``key``.
        ResponseTypeError: *response* is not a dict, JSON string, or a model
            with a ``key`` field.
    """
    if isinstance(response, str):
        try:
            response = orjson.loads(response)
        except orjson.JSONDecodeError as e:
            from application_sdk.common.errors import JsonParseError  # noqa: PLC0415

            raise JsonParseError(cause=e) from e

    if isinstance(response, BaseModel):
        # Read the declared field, not getattr: a model without one is a type
        # error, not a model whose key happens to be missing.
        if "key" not in type(response).model_fields:
            from application_sdk.common.errors import ResponseTypeError  # noqa: PLC0415

            raise ResponseTypeError(
                message=f"Unsupported response type: {type(response).__name__}"
            )
        key = getattr(response, "key")  # BaseModel declares no ``key``; checked above
        # handler.contracts.FileUploadResponse defaults ``key`` to "": an unset
        # key is a missing key, not a request to download the temp directory.
        if not key:
            from application_sdk.common.errors import (  # noqa: PLC0415
                ResponseKeyMissingError,
            )

            raise ResponseKeyMissingError()
    elif isinstance(response, dict):
        # Same rule as the model branch: the dict/JSON form of a handler
        # response with no key carries ``"key": ""``.
        if not response.get("key"):
            from application_sdk.common.errors import (  # noqa: PLC0415
                ResponseKeyMissingError,
            )

            raise ResponseKeyMissingError()
        key = response["key"]
    else:
        from application_sdk.common.errors import ResponseTypeError  # noqa: PLC0415

        raise ResponseTypeError(
            message=f"Unsupported response type: {type(response).__name__}"
        )

    return key


async def _download_upload(key: str, local_path: str) -> None:
    """Download the uploaded file at *key* to *local_path*.

    Raises:
        ObjectStoreNotConfiguredError: On an api-only install, which has no
            object store to read from.
    """
    try:
        from application_sdk.storage.ops import (  # noqa: PLC0415 — lazy: storage.ops imports obstore (heavy Rust ext) at module load, and this module sits on the workflow-sandbox import chain (credentials → here); pinned by the preflight gate's import-hygiene test
            download_file_chunked,
        )
    except ModuleNotFoundError as exc:
        if not worker_only_missing(exc):
            raise
        # api-only install (the API host): there is no object store to read from.
        raise ObjectStoreNotConfiguredError() from exc

    # Chunk large uploads (user-supplied files are uncapped) so a big artifact
    # survives slow egress; small files still stream in a single GET. (BLDX-1513)
    await download_file_chunked(
        key=key,
        local_path=local_path,
    )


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
