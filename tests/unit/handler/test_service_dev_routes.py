"""The dev-only ``POST /workflows/v1/dev/local-vault`` route is opt-in (FND-6129).

The route writes plaintext secrets to ``./local/dapr/secrets/secrets.json``.
Its old guard compared ``DEPLOYMENT_NAME`` with ``"local"``, and
``deployment_name()`` answers ``"local"`` when ``ATLAN_DEPLOYMENT_NAME`` is
unset or empty, so any worker without the variable served it. It is now
registered only on ``ATLAN_ENABLE_DEV_LOCAL_VAULT`` plus a local deployment
name, and answers 404 everywhere else.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from application_sdk._env import deployment_name
from application_sdk.handler import service as svc_module
from application_sdk.handler.service import create_app_handler_service
from tests.unit.handler._service_support import _TestHandler

_ROUTE = "/workflows/v1/dev/local-vault"
_OPT_IN = "ATLAN_ENABLE_DEV_LOCAL_VAULT"
#: Synthetic placeholder values only.
_BODY = {"host": "db.example.invalid", "password": "placeholder-not-a-secret"}


def _client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    deployment: str | None,
    opt_in: str | None,
) -> TestClient:
    """A service built with ``ATLAN_DEPLOYMENT_NAME`` and the opt-in as given.

    ``None`` unsets a variable. ``service.DEPLOYMENT_NAME`` is read from
    ``constants`` at import, so it is set to what :func:`deployment_name`
    answers for the given environment: the same value the worker would hold.
    """
    for name, value in (("ATLAN_DEPLOYMENT_NAME", deployment), (_OPT_IN, opt_in)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(svc_module, "DEPLOYMENT_NAME", deployment_name())
    monkeypatch.chdir(tmp_path)
    app = create_app_handler_service(_TestHandler(), app_name="vault-test")
    return TestClient(app, raise_server_exceptions=False)


def _secrets_file(tmp_path: Path) -> Path:
    return tmp_path / "local" / "dapr" / "secrets" / "secrets.json"


class TestLocalVaultIsOptIn:
    @pytest.mark.parametrize(
        "deployment", [None, ""], ids=["deployment-unset", "deployment-empty"]
    )
    @pytest.mark.parametrize(
        "opt_in", [None, "", "false"], ids=["opt-in-unset", "opt-in-empty", "opt-out"]
    )
    def test_not_served_without_the_opt_in(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        deployment: str | None,
        opt_in: str | None,
    ) -> None:
        """An unset or empty deployment name alone no longer opens the route."""
        client = _client(monkeypatch, tmp_path, deployment=deployment, opt_in=opt_in)
        assert svc_module.DEPLOYMENT_NAME == "local"  # the identity default

        response = client.post(_ROUTE, json=_BODY)

        assert response.status_code == 404
        assert not _secrets_file(tmp_path).exists()

    @pytest.mark.parametrize("deployment", ["production", "ci"])
    def test_not_served_on_a_non_local_deployment_even_with_the_opt_in(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, deployment: str
    ) -> None:
        client = _client(monkeypatch, tmp_path, deployment=deployment, opt_in="true")

        response = client.post(_ROUTE, json=_BODY)

        assert response.status_code == 404
        assert not _secrets_file(tmp_path).exists()

    @pytest.mark.parametrize(
        "deployment", [None, "", "local"], ids=["unset", "empty", "local"]
    )
    def test_served_with_the_opt_in_on_a_local_deployment(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, deployment: str | None
    ) -> None:
        client = _client(monkeypatch, tmp_path, deployment=deployment, opt_in="true")

        response = client.post(_ROUTE, json=_BODY)

        assert response.status_code == 200
        assert response.json()["data"]["credential_guid"]
        assert _secrets_file(tmp_path).exists()


class TestLocalVaultBody:
    @pytest.mark.parametrize(
        "content",
        [b"[1, 2]", b'"a string"', b"not json"],
        ids=["array", "scalar", "malformed"],
    )
    def test_a_body_that_is_not_a_json_object_is_a_422(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: bytes
    ) -> None:
        """Was an AttributeError on ``body.items()``, answered as a 500."""
        client = _client(monkeypatch, tmp_path, deployment=None, opt_in="true")

        response = client.post(
            _ROUTE, content=content, headers={"content-type": "application/json"}
        )

        assert response.status_code == 422
        assert "a string" not in response.text  # the body is never echoed
        assert not _secrets_file(tmp_path).exists()
