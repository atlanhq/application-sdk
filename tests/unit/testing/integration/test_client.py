"""Unit tests for IntegrationTestClient credential conversion."""

from unittest.mock import patch

import httpx
import pytest

from application_sdk.errors.leaves import DependencyUnavailableError
from application_sdk.testing.integration._errors import LocalVaultResponseInvariantError
from application_sdk.testing.integration.client import (
    IntegrationTestClient,
    _from_v3_credentials,
    _to_v3_credentials,
)


class TestToV3Credentials:
    """Tests for the _to_v3_credentials helper."""

    def test_flat_dict(self):
        result = _to_v3_credentials({"host": "localhost", "port": 5432})
        assert {"key": "host", "value": "localhost"} in result
        assert {"key": "port", "value": "5432"} in result

    def test_already_v3_format(self):
        v3_creds = [{"key": "host", "value": "localhost"}]
        assert _to_v3_credentials(v3_creds) is v3_creds

    def test_none_values_skipped(self):
        result = _to_v3_credentials({"host": "localhost", "port": None})
        assert len(result) == 1
        assert result[0]["key"] == "host"

    def test_extra_dict_flattened(self):
        result = _to_v3_credentials(
            {"host": "localhost", "extra": {"ssl": "true", "timeout": "30"}}
        )
        keys = {p["key"] for p in result}
        assert "host" in keys
        assert "extra.ssl" in keys
        assert "extra.timeout" in keys

    def test_bool_value_json_serialized(self):
        result = _to_v3_credentials({"ssl": True})
        assert result[0] == {"key": "ssl", "value": "true"}

    def test_dict_value_json_serialized(self):
        result = _to_v3_credentials({"config": {"nested": "value"}})
        assert result[0]["key"] == "config"
        assert (
            result[0]["value"] == '{"nested":"value"}'
            or '"nested"' in result[0]["value"]
        )

    def test_empty_dict(self):
        assert _to_v3_credentials({}) == []

    def test_does_not_mutate_input(self):
        original = {"host": "localhost", "extra": {"ssl": "true"}}
        _to_v3_credentials(original)
        # Original should still have "extra" key (we shallow-copy)
        assert "extra" in original


class TestFromV3Credentials:
    """Tests for the _from_v3_credentials helper."""

    def test_dict_pass_through(self):
        assert _from_v3_credentials({"host": "localhost"}) == {"host": "localhost"}

    def test_v3_list_to_flat_dict(self):
        creds = [
            {"key": "host", "value": "localhost"},
            {"key": "port", "value": "5432"},
        ]
        assert _from_v3_credentials(creds) == {"host": "localhost", "port": "5432"}

    def test_extra_keys_renested(self):
        creds = [
            {"key": "host", "value": "localhost"},
            {"key": "extra.ssl", "value": "true"},
            {"key": "extra.timeout", "value": "30"},
        ]
        result = _from_v3_credentials(creds)
        assert result["host"] == "localhost"
        assert result["extra"] == {"ssl": "true", "timeout": "30"}


class TestProvisionAndStartWorkflow:
    """Tests for the auto-provisioning behavior in _call_workflow.

    The vault refactor (commit 0a55371d) made /start strip inline credentials
    and require a credential_guid. These tests pin the framework's new contract:
    it must POST credentials to /dev/local-vault and forward only the guid.
    """

    def _client(self) -> IntegrationTestClient:
        return IntegrationTestClient(host="http://app", version="v1")

    def test_workflow_provisions_then_starts(self):
        client = self._client()
        responses = iter(
            [
                {"data": {"credential_guid": "guid-123"}},
                {"success": True, "data": {"workflow_id": "wf-1", "run_id": "run-1"}},
            ]
        )
        with patch.object(
            client, "_post", side_effect=lambda *_a, **_kw: next(responses)
        ) as post:
            response = client.call_api(
                "workflow",
                {
                    "credentials": {"host": "db", "username": "u"},
                    "metadata": {"foo": "bar"},
                },
            )

        assert response["success"] is True
        assert post.call_args_list[0].args[0] == "/dev/local-vault"
        # local-vault must receive flat dict, not v3 pairs
        vault_body = post.call_args_list[0].kwargs["data"]
        assert vault_body == {"host": "db", "username": "u"}

        start_body = post.call_args_list[1].kwargs["data"]
        assert start_body["credential_guid"] == "guid-123"
        assert "credentials" not in start_body
        assert start_body["metadata"] == {"foo": "bar"}

    def test_workflow_skips_provisioning_when_guid_provided(self):
        client = self._client()
        with patch.object(
            client,
            "_post",
            return_value={"success": True, "data": {"workflow_id": "w"}},
        ) as post:
            client.call_api(
                "workflow",
                {"credential_guid": "preset-guid", "metadata": {}},
            )

        assert post.call_count == 1
        endpoint = post.call_args.args[0]
        assert endpoint != "/dev/local-vault"

    def test_provision_raises_when_guid_missing(self):
        """Vault reachable (has _http_status), returned no guid -> generic raise."""
        client = self._client()
        with (
            patch.object(
                client,
                "_post",
                return_value={"_http_status": 200, "success": False, "error": "boom"},
            ),
            pytest.raises(LocalVaultResponseInvariantError, match="credential_guid"),
        ):
            client._provision_credentials({"host": "db"})

    def test_provision_raises_clear_error_on_connection_failure(self):
        """Transport failure (no _http_status) -> surface the real cause."""
        client = self._client()
        err_response = {
            "success": False,
            "error": {
                "code": "CONNECTION_FAILED",
                "message": "Cannot connect to server at http://app.",
                "details": "ConnectionRefusedError",
            },
        }
        with (
            patch.object(client, "_post", return_value=err_response),
            pytest.raises(DependencyUnavailableError, match="Could not reach"),
        ):
            client._provision_credentials({"host": "db"})

    def test_provision_raises_clear_error_on_timeout(self):
        """Timeout (no _http_status) -> surface the real cause."""
        client = self._client()
        err_response = {
            "success": False,
            "error": {
                "code": "REQUEST_TIMEOUT",
                "message": "Request timed out after 30s",
                "details": "ReadTimeoutError",
            },
        }
        with (
            patch.object(client, "_post", return_value=err_response),
            pytest.raises(DependencyUnavailableError, match="Could not reach"),
        ):
            client._provision_credentials({"host": "db"})

    def test_provision_raises_on_5xx(self):
        """5xx from local-vault -> raises with status, not silently treated as 403."""
        client = self._client()
        with (
            patch.object(
                client,
                "_post",
                return_value={"_http_status": 500, "error": "internal"},
            ),
            pytest.raises(LocalVaultResponseInvariantError, match="status=500"),
        ):
            client._provision_credentials({"host": "db"})

    def test_provision_does_not_leak_response_body_into_error(self):
        """Error message should not interpolate the full response dict (avoids
        echoing potentially sensitive 4xx detail payloads)."""
        client = self._client()
        with (
            patch.object(
                client,
                "_post",
                return_value={
                    "_http_status": 422,
                    "detail": [{"loc": ["body"], "msg": "secret-looking-value"}],
                },
            ),
            pytest.raises(LocalVaultResponseInvariantError) as exc_info,
        ):
            client._provision_credentials({"host": "db"})
        assert "secret-looking-value" not in str(exc_info.value)

    @pytest.mark.parametrize(
        "gated",
        [
            {"detail": "Dev-only endpoint", "_http_status": 403},
            {"detail": "Not Found", "_http_status": 404},
        ],
        ids=["403-older-server", "404-route-not-registered"],
    )
    def test_workflow_falls_back_to_inline_when_local_vault_gated_off(self, gated):
        """A server that does not serve /dev/local-vault answers 404 (FND-6129).

        Older servers answered 403. Either way the framework must not break
        those tests: provisioning returns None and the workflow start receives
        credentials inline (as v3 pairs).
        """
        client = self._client()
        responses = iter(
            [
                gated,
                {"success": True, "data": {"workflow_id": "w"}},
            ]
        )
        with patch.object(
            client, "_post", side_effect=lambda *_a, **_kw: next(responses)
        ) as post:
            client.call_api(
                "workflow",
                {"credentials": {"host": "db", "username": "u"}, "metadata": {}},
            )

        assert post.call_count == 2
        start_body = post.call_args_list[1].kwargs["data"]
        assert "credential_guid" not in start_body
        assert start_body["credentials"] == [
            {"key": "host", "value": "db"},
            {"key": "username", "value": "u"},
        ]

    def test_workflow_accepts_v3_credentials_list(self):
        """Scenarios that hand-craft v3 pair lists still get flattened for vault."""
        client = self._client()
        responses = iter(
            [
                {"data": {"credential_guid": "guid-xyz"}},
                {"success": True, "data": {"workflow_id": "w"}},
            ]
        )
        with patch.object(
            client, "_post", side_effect=lambda *_a, **_kw: next(responses)
        ) as post:
            client.call_api(
                "workflow",
                {
                    "credentials": [
                        {"key": "host", "value": "db"},
                        {"key": "extra.ssl", "value": "true"},
                    ]
                },
            )

        vault_body = post.call_args_list[0].kwargs["data"]
        assert vault_body == {"host": "db", "extra": {"ssl": "true"}}


class TestHttpTransport:
    """_get/_post map httpx outcomes onto the client's result dicts."""

    @pytest.fixture
    def client(self):
        return IntegrationTestClient(host="http://app", version="v1", timeout=7)

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_json_body_carries_http_status(self, client, method):
        response = httpx.Response(202, json={"success": True})
        with patch(f"httpx.{method}", return_value=response) as call:
            result = (
                client._get("/x") if method == "get" else client._post("/x", {"a": 1})
            )
        assert result == {"success": True, "_http_status": 202}
        assert call.call_args.args[0] == "http://app/workflows/v1/x"
        assert call.call_args.kwargs["timeout"] == 7
        assert call.call_args.kwargs["follow_redirects"] is True

    def test_non_json_body_is_invalid_response(self, client):
        response = httpx.Response(502, text="bad gateway")
        with patch("httpx.get", return_value=response):
            result = client._get("/x")
        assert result["error"]["code"] == "INVALID_RESPONSE"
        assert result["error"]["body"] == "bad gateway"
        assert result["_http_status"] == 502

    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize(
        ("error", "code"),
        [
            (httpx.ConnectError("refused"), "CONNECTION_FAILED"),
            (httpx.ReadTimeout("slow"), "REQUEST_TIMEOUT"),
            (httpx.RemoteProtocolError("garbled"), "REQUEST_FAILED"),
            (httpx.InvalidURL("Invalid port: 'nope'"), "REQUEST_FAILED"),
        ],
    )
    def test_transport_errors_become_error_results(self, client, method, error, code):
        with patch(f"httpx.{method}", side_effect=error):
            result = (
                client._get("/x") if method == "get" else client._post("/x", {"a": 1})
            )
        assert result["success"] is False
        assert result["error"]["code"] == code
