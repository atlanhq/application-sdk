"""Handler service tests: the outcome rows of the /auth and /metadata routes."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from application_sdk.errors.leaves import (
    AuthError,
    InternalError,
    SourceUnavailableError,
)
from application_sdk.handler.base import Handler
from application_sdk.handler.contracts import (
    AuthInput,
    AuthOutput,
    MetadataInput,
    MetadataOutput,
)
from application_sdk.handler.routes import AUTH_TEST_EVENT, METADATA_FETCH_EVENT
from tests.unit.handler._service_support import (
    _AuthFailedHandler,
    _AuthTypedFailureHandler,
    _AuthUnhandledExceptionHandler,
    _make_client,
    _TestHandler,
)

_AUTH_BODY = {"credentials": [], "connection_id": "test-conn"}


class _WrongPasswordHandler(_TestHandler):
    async def test_auth(self, input: AuthInput) -> AuthOutput:
        raise AuthError(
            message="The source rejected the credentials.",
            suggested_action="Check the username and password.",
        )


class _SourceDownHandler(_TestHandler):
    async def test_auth(self, input: AuthInput) -> AuthOutput:
        raise SourceUnavailableError(message="The source did not answer.")


class _AuthHTTPExceptionHandler(_TestHandler):
    def __init__(self, status: int) -> None:
        super().__init__()
        self.status = status

    async def test_auth(self, input: AuthInput) -> AuthOutput:
        raise HTTPException(status_code=self.status, detail="refused")


class _MetadataHTTPExceptionHandler(_TestHandler):
    async def fetch_metadata(self, input: MetadataInput) -> MetadataOutput:
        raise HTTPException(status_code=503, detail="catalog offline")


class _MetadataCrashHandler(_TestHandler):
    async def fetch_metadata(self, input: MetadataInput) -> MetadataOutput:
        raise RuntimeError("catalog listing broke")


def _rows(mock_logger: MagicMock, level: str, event: str) -> list[dict[str, Any]]:
    return [
        c.kwargs["extra"]
        for c in getattr(mock_logger, level).call_args_list
        if c.args and c.args[0] == event
    ]


def _post(handler: Handler, path: str, body: dict[str, Any]) -> tuple[int, MagicMock]:
    client = _make_client(handler)
    with patch("application_sdk.handler.routes.logger") as mock_logger:
        response = client.post(path, json=body)
    return response.status_code, mock_logger


class TestAuthOutcomeRow:
    def test_success(self) -> None:
        status, ml = _post(_TestHandler(), "/workflows/v1/auth", _AUTH_BODY)

        assert status == 200
        [row] = _rows(ml, "info", AUTH_TEST_EVENT)
        assert row["app_name"] == "test-app"
        assert row["entrypoint"] == "<implicit>"
        assert row["outcome"] == "success"
        assert row["reason"] == "success"
        assert row["request_id"]
        assert not any(key.startswith("failure.") for key in row)

    def test_typed_failure_carries_its_code_audience_and_action(self) -> None:
        status, ml = _post(_AuthTypedFailureHandler(), "/workflows/v1/auth", _AUTH_BODY)

        assert status == 401
        [row] = _rows(ml, "info", AUTH_TEST_EVENT)
        assert row["outcome"] == "failed"
        assert row["reason"] == AuthError.code
        assert row["failure.audience"] == AuthError.audience.value
        assert row["failure.message"] == "The source rejected the credentials."
        assert row["failure.suggested_action"] == "Check the username and password."

    def test_untyped_failure_has_its_status_as_reason(self) -> None:
        status, ml = _post(_AuthFailedHandler(), "/workflows/v1/auth", _AUTH_BODY)

        assert status == 401
        [row] = _rows(ml, "info", AUTH_TEST_EVENT)
        assert row["outcome"] == "failed"
        assert row["reason"] == "failed"
        assert not any(key.startswith("failure.") for key in row)

    def test_a_raised_client_error_is_a_client_fault_at_info(self) -> None:
        status, ml = _post(_WrongPasswordHandler(), "/workflows/v1/auth", _AUTH_BODY)

        assert status == 401
        assert _rows(ml, "error", AUTH_TEST_EVENT) == []
        [row] = _rows(ml, "info", AUTH_TEST_EVENT)
        assert row["outcome"] == "client_fault"
        assert row["reason"] == AuthError.code
        assert row["failure.suggested_action"] == "Check the username and password."

    def test_an_untyped_raise_is_a_crash_at_error_without_its_text(self) -> None:
        status, ml = _post(
            _AuthUnhandledExceptionHandler(), "/workflows/v1/auth", _AUTH_BODY
        )

        assert status == 500
        [row] = _rows(ml, "error", AUTH_TEST_EVENT)
        assert row["outcome"] == "crashed"
        assert row["reason"] == InternalError.code
        assert "unexpected db connection error" not in row["failure.message"]

    def test_a_leaf_whose_details_cannot_build_still_answers_typed(self) -> None:
        client = _make_client(_SourceDownHandler())
        with (
            patch.object(
                SourceUnavailableError,
                "to_failure_details",
                side_effect=ValueError("rejected evidence"),
            ),
            patch("application_sdk.handler.routes.logger") as ml,
        ):
            response = client.post("/workflows/v1/auth", json=_AUTH_BODY)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == InternalError.code
        [row] = _rows(ml, "error", AUTH_TEST_EVENT)
        assert row["outcome"] == "crashed"
        assert row["reason"] == InternalError.code

    def test_a_5xx_http_exception_is_a_crash_at_error(self) -> None:
        status, ml = _post(
            _AuthHTTPExceptionHandler(503), "/workflows/v1/auth", _AUTH_BODY
        )

        assert status == 503
        [row] = _rows(ml, "error", AUTH_TEST_EVENT)
        assert row["outcome"] == "crashed"
        assert row["reason"] == "HTTPException"

    def test_a_4xx_http_exception_writes_no_row(self) -> None:
        status, ml = _post(
            _AuthHTTPExceptionHandler(400), "/workflows/v1/auth", _AUTH_BODY
        )

        assert status == 400
        assert _rows(ml, "info", AUTH_TEST_EVENT) == []
        assert _rows(ml, "error", AUTH_TEST_EVENT) == []


class TestMetadataOutcomeRow:
    def test_success(self) -> None:
        status, ml = _post(
            _TestHandler(), "/workflows/v1/metadata", {"credentials": []}
        )

        assert status == 200
        [row] = _rows(ml, "info", METADATA_FETCH_EVENT)
        assert row["outcome"] == "success"
        assert row["reason"] == "success"
        assert not any(key.startswith("failure.") for key in row)

    def test_a_raise_is_a_crash_at_error(self) -> None:
        status, ml = _post(
            _MetadataCrashHandler(), "/workflows/v1/metadata", {"credentials": []}
        )

        assert status == 500
        [row] = _rows(ml, "error", METADATA_FETCH_EVENT)
        assert row["outcome"] == "crashed"
        assert row["reason"] == InternalError.code
        assert "catalog listing broke" not in row["failure.message"]

    def test_a_5xx_http_exception_is_a_crash_at_error(self) -> None:
        status, ml = _post(
            _MetadataHTTPExceptionHandler(),
            "/workflows/v1/metadata",
            {"credentials": []},
        )

        assert status == 503
        [row] = _rows(ml, "error", METADATA_FETCH_EVENT)
        assert row["outcome"] == "crashed"
        assert row["reason"] == "HTTPException"


def test_every_row_key_reaches_the_exported_record() -> None:
    """The worker's logger drops a key it does not allow; none of these may be."""
    from application_sdk.observability.logger_adaptor import _build_extra_dict

    _, ml = _post(_AuthTypedFailureHandler(), "/workflows/v1/auth", _AUTH_BODY)
    [row] = _rows(ml, "info", AUTH_TEST_EVENT)

    assert _build_extra_dict(row).keys() == row.keys()
