"""Unit tests for the e2e build-identity response header (FND-6348)."""

from __future__ import annotations

import warnings

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from application_sdk.common.build_identity import BUILD_ID_ENV, BUILD_ID_HEADER
from application_sdk.handler import DefaultHandler
from application_sdk.server.middleware import BuildIdentityHeaderMiddleware

BUILD = "sdr-test-1234abcd-9f8e7d6c"


def _app() -> FastAPI:
    app = FastAPI()

    @app.post("/api/events/")
    def events() -> dict[str, str]:
        return {"status": "ok"}

    app.add_middleware(BuildIdentityHeaderMiddleware, build_id=BUILD)
    return app


class TestMiddleware:
    @pytest.mark.parametrize(
        ("method", "path", "status"),
        [
            ("POST", "/api/events/", 200),
            ("GET", "/api/events/", 405),
            ("GET", "/nowhere", 404),
        ],
        ids=["served", "wrong-method", "no-route"],
    )
    def test_every_response_carries_the_build(
        self, method: str, path: str, status: int
    ) -> None:
        response = TestClient(_app()).request(method, path)
        assert response.status_code == status
        assert response.headers[BUILD_ID_HEADER] == BUILD


class TestServiceWiring:
    def _health(self) -> dict[str, str]:
        from application_sdk.handler.service import create_app_handler_service

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            app = create_app_handler_service(DefaultHandler(), app_name="demo")
        return dict(TestClient(app).get("/server/health").headers)

    def test_an_e2e_image_sends_its_build(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(BUILD_ID_ENV, BUILD)
        assert self._health()[BUILD_ID_HEADER.lower()] == BUILD

    @pytest.mark.parametrize(
        "value", [None, "", "   "], ids=["unset", "empty", "blank"]
    )
    def test_an_unstamped_image_sends_no_header(
        self, monkeypatch: pytest.MonkeyPatch, value: str | None
    ) -> None:
        if value is None:
            monkeypatch.delenv(BUILD_ID_ENV, raising=False)
        else:
            monkeypatch.setenv(BUILD_ID_ENV, value)
        assert BUILD_ID_HEADER.lower() not in self._health()
