"""Unit tests for GCS bindings in create_store_from_binding.

Covers service-account credentials, the service-account fields constant and
external-account ADC detection.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import msgspec
import pytest

from application_sdk.storage.binding import (
    GCS_SERVICE_ACCOUNT_FIELDS,
    _adc_is_external_account,
    create_store_from_binding,
)
from tests.unit.storage._binding_support import (
    _isolate_aws_region_env,  # noqa: F401
    _write_component,
)

FULL_SA_META = {
    "bucket": "my-bucket",
    "type": "service_account",
    "project_id": "my-project",
    "private_key_id": "key-id-123",
    "private_key": "-----BEGIN RSA PRIVATE KEY-----\\nMIIE...\\n-----END RSA PRIVATE KEY-----\\n",
    "client_email": "sa@my-project.iam.gserviceaccount.com",
    "client_id": "123456789",
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token",
    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
    "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/sa",
    "universe_domain": "googleapis.com",
}


# ---------------------------------------------------------------------------
# GCS tests
# ---------------------------------------------------------------------------


class TestGCSStoreCredentials:
    @patch("obstore.store.GCSStore")
    def test_full_sa_metadata_passed_as_service_account_key(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.gcs", FULL_SA_META
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        call_kwargs = mock_gcs_cls.call_args
        assert call_kwargs.kwargs["bucket"] == "my-bucket"
        config = call_kwargs.kwargs["config"]
        assert "google_service_account_key" in config
        sa_json = msgspec.json.decode(config["google_service_account_key"])
        assert sa_json["project_id"] == "my-project"
        assert sa_json["client_email"] == "sa@my-project.iam.gserviceaccount.com"
        assert sa_json["universe_domain"] == "googleapis.com"

    @patch("obstore.store.GCSStore")
    def test_project_id_only_falls_through_to_adc(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """bucket + project_id only → config=None so WIF / ADC takes over (PR #1897)."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.gcs",
            {"bucket": "prod-bucket", "project_id": "my-project"},
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_gcs_cls.call_args.kwargs["config"]
        assert config is None
        assert mock_gcs_cls.call_args.kwargs["bucket"] == "prod-bucket"

    @patch("obstore.store.GCSStore")
    def test_identifier_fields_without_private_key_fall_through_to_adc(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """project_id + client_email without private_key → config=None (not a partial SA JSON)."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.gcs",
            {
                "bucket": "b",
                "project_id": "proj",
                "client_email": "sa@proj.iam.gserviceaccount.com",
            },
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_gcs_cls.call_args.kwargs["config"]
        assert config is None

    @patch("obstore.store.GCSStore")
    def test_no_sa_fields_passes_config_none(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """bucket only → config=None."""
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.gcs", {"bucket": "dev-bucket"}
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        assert mock_gcs_cls.call_args.kwargs["config"] is None

    @patch("obstore.store.GCSStore")
    def test_private_key_newlines_normalized(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """Escaped \\n from Helm templating should become real newlines."""
        meta = {
            "bucket": "b",
            "type": "service_account",
            "private_key": "-----BEGIN KEY-----\\ndata\\n-----END KEY-----\\n",
        }
        components_dir = _write_component(tmp_path, "objectstore", "bindings.gcs", meta)
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        sa_json = msgspec.json.decode(
            mock_gcs_cls.call_args.kwargs["config"]["google_service_account_key"]
        )
        assert "\\n" not in sa_json["private_key"]
        assert "\n" in sa_json["private_key"]

    @patch("obstore.store.GCSStore")
    def test_bindings_gcp_bucket_type_also_works(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """Both 'bindings.gcs' and 'bindings.gcp.bucket' should route to GCS."""
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.gcp.bucket", {"bucket": "alt-bucket"}
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        assert mock_gcs_cls.call_args.kwargs["bucket"] == "alt-bucket"

    @patch("obstore.store.GCSStore")
    def test_private_key_id_alone_triggers_sa_json(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """private_key_id without private_key also triggers SA JSON build."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.gcs",
            {"bucket": "b", "private_key_id": "kid-123", "client_email": "sa@x.com"},
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_gcs_cls.call_args.kwargs["config"]
        assert config is not None
        assert "google_service_account_key" in config

    @patch("obstore.store.GCSStore")
    def test_config_key_is_google_service_account_key(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        """Verify the obstore config key matches cloud.py ('google_service_account_key')."""
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.gcs", FULL_SA_META
        )
        mock_gcs_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_gcs_cls.call_args.kwargs["config"]
        assert "google_service_account_key" in config
        assert "service_account_key" not in config


class TestGCSServiceAccountFieldsConstant:
    def test_contains_required_fields(self) -> None:
        required = {
            "type",
            "project_id",
            "private_key_id",
            "private_key",
            "client_email",
            "client_id",
            "auth_uri",
            "token_uri",
            "auth_provider_x509_cert_url",
            "client_x509_cert_url",
            "universe_domain",
        }
        assert required == set(GCS_SERVICE_ACCOUNT_FIELDS)


class TestAdcIsExternalAccount:
    """`_adc_is_external_account` — the WIF carve-out probe (reads a local ADC
    file only, never networks). Must stay total: a malformed creds file must
    return False, never crash boot in `_create_infrastructure`."""

    def test_no_env_returns_false(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            assert _adc_is_external_account() is False

    def test_external_account_returns_true(self, tmp_path: Path) -> None:
        cred = tmp_path / "wif.json"
        cred.write_text(msgspec.json.encode({"type": "external_account"}).decode())
        with patch.dict(
            os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": str(cred)}, clear=True
        ):
            assert _adc_is_external_account() is True

    def test_service_account_key_returns_false(self, tmp_path: Path) -> None:
        cred = tmp_path / "sa.json"
        cred.write_text(msgspec.json.encode({"type": "service_account"}).decode())
        with patch.dict(
            os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": str(cred)}, clear=True
        ):
            assert _adc_is_external_account() is False

    def test_missing_file_returns_false(self, tmp_path: Path) -> None:
        with patch.dict(
            os.environ,
            {"GOOGLE_APPLICATION_CREDENTIALS": str(tmp_path / "absent.json")},
            clear=True,
        ):
            assert _adc_is_external_account() is False

    @pytest.mark.parametrize("payload", ["[]", "null", "42", '"external_account"'])
    def test_non_dict_json_returns_false_not_attributeerror(
        self, tmp_path: Path, payload: str
    ) -> None:
        # Regression guard: a creds file that parses to a non-dict must fall
        # through to False (let obstore surface the error) rather than raising
        # AttributeError on `.get("type")` and crashing boot.
        cred = tmp_path / "bad.json"
        cred.write_text(payload)
        with patch.dict(
            os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": str(cred)}, clear=True
        ):
            assert _adc_is_external_account() is False
