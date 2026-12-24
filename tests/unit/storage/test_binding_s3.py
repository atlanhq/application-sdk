"""Unit tests for S3 bindings in create_store_from_binding.

Covers static credentials, empty-config hardening, behaviour and
compatibility knobs, assume-role, secret key refs and AWS endpoint detection.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from application_sdk._obstore_config import endpoint_is_aws
from application_sdk.storage.binding import (
    create_store_from_binding,
    create_store_from_binding_with_put_attrs,
)
from application_sdk.storage.errors import (
    StorageConfigError,
)
from tests.unit.storage._binding_support import (
    _isolate_aws_region_env,  # noqa: F401
    _write_component,
)

# ---------------------------------------------------------------------------
# S3 tests
# ---------------------------------------------------------------------------


class TestS3StaticCredentials:
    @patch("obstore.store.S3Store")
    def test_access_and_secret_key_translated(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "region": "us-east-1",
                "accessKey": "AK",
                "secretKey": "SK",
            },
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_access_key_id"] == "AK"
        assert config["aws_secret_access_key"] == "SK"
        assert config["aws_region"] == "us-east-1"

    @patch("obstore.store.S3Store")
    def test_session_token_translated(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "region": "us-east-1",
                "accessKey": "AK",
                "secretKey": "SK",
                "sessionToken": "TOKEN",
            },
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_session_token"] == "TOKEN"

    @patch("obstore.store.S3Store")
    def test_blank_yaml_keys_fall_back_to_ambient_credentials(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        # A bare ``value:`` parses to YAML null; it must read as unset, not as
        # the literal key id "None".
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        (components_dir / "objectstore.yaml").write_text(
            "apiVersion: dapr.io/v1alpha1\n"
            "kind: Component\n"
            "metadata:\n"
            "  name: objectstore\n"
            "spec:\n"
            "  type: bindings.aws.s3\n"
            "  metadata:\n"
            "    - name: bucket\n"
            "      value: b\n"
            "    - name: region\n"
            "      value: us-east-1\n"
            "    - name: accessKey\n"
            "      value:\n"
            "    - name: secretKey\n"
            "      value:\n"
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"] or {}
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config

    @patch("obstore.store.S3Store")
    def test_blank_value_and_blank_secret_ref_fall_back_to_ambient_credentials(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        # A bare ``secretKeyRef:`` is null too; Dapr skips it, so it must not be
        # dereferenced as a ref once a null ``value`` stops shadowing it.
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        (components_dir / "objectstore.yaml").write_text(
            "apiVersion: dapr.io/v1alpha1\n"
            "kind: Component\n"
            "metadata:\n"
            "  name: objectstore\n"
            "spec:\n"
            "  type: bindings.aws.s3\n"
            "  metadata:\n"
            "    - name: bucket\n"
            "      value: b\n"
            "    - name: region\n"
            "      value: us-east-1\n"
            "    - name: accessKey\n"
            "      value:\n"
            "      secretKeyRef:\n"
            "    - name: secretKey\n"
            "      value:\n"
            "      secretKeyRef:\n"
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"] or {}
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config

    @patch("obstore.store.S3Store")
    def test_access_key_only_warns_and_omits_credentials(
        self, mock_s3_cls: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Empirically confirmed: obstore mixes config access_key_id with env
        # secret_access_key when only one half of the pair is in config.  The
        # mismatched pair signs requests as the wrong identity (if env creds are
        # present) or fails authentication.  We must emit neither key so the
        # store falls back cleanly to the ambient credential chain.
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ENV-ACCESS-KEY")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "ENV-SECRET-KEY")
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1", "accessKey": "AK"},
        )
        mock_s3_cls.return_value = MagicMock()
        with patch("application_sdk.storage.binding._get_logger") as mock_logger_fn:
            mock_logger = MagicMock()
            mock_logger_fn.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"] or {}
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config
        mock_logger.warning.assert_called_once()
        assert "only one was set" in mock_logger.warning.call_args.args[0]

    @patch("obstore.store.S3Store")
    def test_secret_key_only_warns_and_omits_credentials(
        self, mock_s3_cls: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ENV-ACCESS-KEY")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "ENV-SECRET-KEY")
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1", "secretKey": "SK"},
        )
        mock_s3_cls.return_value = MagicMock()
        with patch("application_sdk.storage.binding._get_logger") as mock_logger_fn:
            mock_logger = MagicMock()
            mock_logger_fn.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"] or {}
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config
        mock_logger.warning.assert_called_once()

    @patch("obstore.store.S3Store")
    def test_session_token_without_key_pair_warns_and_is_ignored(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        # STS session tokens require base credentials by definition; a bare
        # sessionToken is a misconfiguration that should warn rather than
        # silently fall back (symmetric with the half-pair warning above).
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1", "sessionToken": "TOKEN"},
        )
        mock_s3_cls.return_value = MagicMock()
        with patch("application_sdk.storage.binding._get_logger") as mock_logger_fn:
            mock_logger = MagicMock()
            mock_logger_fn.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"] or {}
        assert "aws_session_token" not in config
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config
        mock_logger.warning.assert_called_once()
        assert (
            "sessionToken requires accessKey" in mock_logger.warning.call_args.args[0]
        )


class TestS3EmptyConfigHardening:
    @patch("obstore.store.S3Store")
    def test_bucket_only_passes_config_none(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        """Bucket+region only → no credential keys emitted, IRSA / instance-profile activates."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"] or {}
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config

    @patch("obstore.store.S3Store")
    def test_empty_string_region_treated_as_missing(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        """An empty-string region must not be emitted into the obstore config."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": ""},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config is None or "aws_region" not in (config or {})


class TestS3BehaviorKnobs:
    @patch("obstore.store.S3Store")
    def test_endpoint_and_force_path_style(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "region": "us-east-1",
                "endpoint": "http://minio:9000",
                "forcePathStyle": "true",
            },
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_endpoint"] == "http://minio:9000"
        assert config["aws_virtual_hosted_style_request"] == "false"
        assert mock_s3_cls.call_args.kwargs["client_options"]["user_agent"] == (
            "aws-sdk-go-v2 atlan-application-sdk"
        )

    @patch("obstore.store.S3Store")
    def test_force_path_style_case_insensitive(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        for val in ("True", "TRUE", "1"):
            components_dir = _write_component(
                tmp_path / val,
                "objectstore",
                "bindings.aws.s3",
                {"bucket": "b", "endpoint": "http://x", "forcePathStyle": val},
            )
            mock_s3_cls.return_value = MagicMock()
            create_store_from_binding("objectstore", components_dir=components_dir)
            config = mock_s3_cls.call_args.kwargs["config"]
            assert config.get("aws_virtual_hosted_style_request") == "false", (
                f"failed for {val!r}"
            )

    @patch("obstore.store.S3Store")
    def test_disable_ssl_sets_allow_http(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "disableSSL": "true"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_s3_cls.call_args.kwargs["client_options"]
        assert client_options["allow_http"] is True

    @patch("obstore.store.S3Store")
    def test_insecure_ssl_sets_allow_invalid_certs(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "insecureSSL": "true"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_s3_cls.call_args.kwargs["client_options"]
        assert client_options["allow_invalid_certificates"] is True

    @patch("obstore.store.S3Store")
    def test_no_endpoint_no_path_style_no_user_agent(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs.get("config") or {}
        assert "aws_endpoint" not in config
        assert "aws_virtual_hosted_style_request" not in config
        client_options = mock_s3_cls.call_args.kwargs["client_options"]
        # BLDX-1513: overall-request timeout is a 30m backstop; read_timeout
        # (90s, progress-based) is the primary liveness bound plumbed to obstore.
        assert client_options.get("timeout") == "30m"
        assert client_options.get("read_timeout") == "90s"
        assert client_options.get("user_agent", "").startswith("atlan-application-sdk")

    @pytest.mark.parametrize(
        "endpoint", ["http://minio:9000", "HTTP://minio:9000", "Http://minio:9000"]
    )
    @patch("obstore.store.S3Store")
    def test_http_endpoint_infers_allow_http_without_disable_ssl(
        self, mock_s3_cls: MagicMock, tmp_path: Path, endpoint: str
    ) -> None:
        # endpoint.lower().startswith("http://") — RFC 3986 schemes are
        # case-insensitive; test all three casing variants.
        components_dir = _write_component(
            tmp_path / endpoint[:4],
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "endpoint": endpoint},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_s3_cls.call_args.kwargs["client_options"]
        assert client_options["allow_http"] is True

    @patch("obstore.store.S3Store")
    def test_https_endpoint_does_not_set_allow_http(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "endpoint": "https://s3.example.com"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_s3_cls.call_args.kwargs["client_options"]
        assert "allow_http" not in client_options

    @patch.dict(os.environ, {"AWS_REGION": "ap-south-1"}, clear=False)
    @patch("obstore.store.S3Store")
    def test_region_falls_back_to_aws_region_env(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        # No region in metadata → use AWS_REGION (as Dapr's LoadDefaultConfig
        # would) instead of letting obstore silently default to us-east-1.
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_region"] == "ap-south-1"

    @patch.dict(os.environ, {"AWS_DEFAULT_REGION": "ap-south-1"}, clear=False)
    @patch("obstore.store.S3Store")
    def test_region_falls_back_to_aws_default_region_env(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        # AWS_REGION absent; AWS_DEFAULT_REGION is the second fallback arm.
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_region"] == "ap-south-1"

    @patch.dict(os.environ, {"AWS_REGION": "ap-south-1"}, clear=False)
    @patch("obstore.store.S3Store")
    def test_metadata_region_takes_precedence_over_env(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "eu-west-1"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_region"] == "eu-west-1"


class TestS3AssumeRole:
    @patch(
        "application_sdk.storage._credential_providers._RegionFallbackStsCredentialProvider"
    )
    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("boto3.Session")
    @patch("obstore.store.S3Store")
    def test_assume_role_sets_credential_provider(
        self,
        mock_s3_cls: MagicMock,
        mock_session_cls: MagicMock,
        mock_sts_cls: MagicMock,
        mock_fallback_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("AWS_REGION", raising=False)
        mock_s3_cls.return_value = MagicMock()
        mock_sts_cls.return_value = MagicMock()
        mock_fallback_cls.return_value = MagicMock()
        mock_session_cls.return_value = MagicMock(region_name=None)

        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "region": "eu-south-2",
                "assumeRoleArn": "arn:aws:iam::123:role/MyRole",
                "sessionName": "my-session",
            },
        )
        create_store_from_binding("objectstore", components_dir=components_dir)

        # metadata.region is the fallback STS endpoint, not the session region.
        mock_fallback_cls.assert_called_once()
        mock_sts_cls.assert_not_called()
        assert "region_name" not in mock_session_cls.call_args_list[0].kwargs
        call_kwargs = mock_s3_cls.call_args.kwargs
        assert call_kwargs["credential_provider"] is not None
        config = call_kwargs.get("config") or {}
        assert "aws_access_key_id" not in config
        assert "aws_secret_access_key" not in config

    @patch("application_sdk.storage._credential_providers.make_s3_assume_role_provider")
    @patch("obstore.store.S3Store")
    def test_assume_role_fallback_region_is_the_store_region_from_env(
        self,
        mock_s3_cls: MagicMock,
        mock_factory: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # No metadata.region: the store's region comes from AWS_REGION, and
        # boto3 would resolve a different one from AWS_DEFAULT_REGION. The STS
        # fallback must be the region the store actually uses.
        monkeypatch.setenv("AWS_REGION", "eu-south-2")
        monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
        mock_s3_cls.return_value = MagicMock()
        mock_factory.return_value = MagicMock()

        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "assumeRoleArn": "arn:aws:iam::123:role/MyRole"},
        )
        create_store_from_binding("objectstore", components_dir=components_dir)

        assert mock_factory.call_args.kwargs["fallback_region"] == "eu-south-2"
        config = mock_s3_cls.call_args.kwargs.get("config") or {}
        assert config.get("aws_region") == "eu-south-2"

    @pytest.mark.parametrize(
        ("external_id", "expected"),
        [("ext-id-123", "ext-id-123"), ("", None), (None, None)],
    )
    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("boto3.Session")
    @patch("obstore.store.S3Store")
    def test_external_id_reaches_the_sts_call(
        self,
        mock_s3_cls: MagicMock,
        mock_session_cls: MagicMock,
        mock_sts_cls: MagicMock,
        tmp_path: Path,
        external_id: str | None,
        expected: str | None,
    ) -> None:
        """``externalId`` reaches AssumeRole as ``ExternalId``, as CloudStore's
        ``extra.aws_external_id`` does; a blank one is dropped."""
        meta = {"bucket": "b", "assumeRoleArn": "arn:aws:iam::123:role/MyRole"}
        if external_id is not None:
            meta["externalId"] = external_id
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.aws.s3", meta
        )
        create_store_from_binding("objectstore", components_dir=components_dir)

        sts_kwargs = mock_sts_cls.call_args.kwargs
        if expected is None:
            assert "ExternalId" not in sts_kwargs
        else:
            assert sts_kwargs["ExternalId"] == expected
        assert "aws_external_id" not in (mock_s3_cls.call_args.kwargs["config"] or {})

    def test_trust_anchor_arn_raises_config_error(self, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "trustAnchorArn": "arn:aws:rolesanywhere::123:trust-anchor/abc",
            },
        )
        with pytest.raises(StorageConfigError, match="IAM Roles Anywhere"):
            create_store_from_binding("objectstore", components_dir=components_dir)

    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("boto3.Session")
    @patch("obstore.store.S3Store")
    def test_partial_base_creds_warns_and_ignores(
        self,
        mock_s3_cls: MagicMock,
        mock_session_cls: MagicMock,
        mock_sts_cls: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Only accessKey (no secretKey) with assumeRoleArn → warning, both dropped."""
        mock_s3_cls.return_value = MagicMock()
        mock_sts_cls.return_value = MagicMock()
        mock_session_cls.return_value = MagicMock()

        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "assumeRoleArn": "arn:aws:iam::123:role/R",
                "accessKey": "AK",
                "sessionToken": "STOKEN",
                # secretKey intentionally omitted — triggers the partial-creds path
            },
        )
        with patch("application_sdk.storage.binding._get_logger") as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        mock_logger.warning.assert_called_once()
        warning_msg = mock_logger.warning.call_args.args[0]
        assert "accessKey" in warning_msg or "base credentials" in warning_msg

        # All three base creds (key, secret, token) must be absent from the Session call
        session_kwargs = mock_session_cls.call_args.kwargs
        assert "aws_access_key_id" not in session_kwargs
        assert "aws_secret_access_key" not in session_kwargs
        assert "aws_session_token" not in session_kwargs

    @patch.dict(os.environ, {"AWS_REGION": "ap-south-1"}, clear=False)
    @patch(
        "application_sdk.storage._credential_providers._RegionFallbackStsCredentialProvider"
    )
    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("boto3.Session")
    @patch("obstore.store.S3Store")
    def test_assume_role_region_not_scoped_to_sts_session(
        self,
        mock_s3_cls: MagicMock,
        mock_session_cls: MagicMock,
        mock_sts_cls: MagicMock,
        mock_fallback_cls: MagicMock,
        tmp_path: Path,
    ) -> None:
        # resolved_region (env fallback here) still lands on the S3 store's own
        # config, but must never reach the STS session — that breaks AssumeRole
        # for opt-in AWS regions (e.g. me-central-1).
        mock_s3_cls.return_value = MagicMock()
        mock_sts_cls.return_value = MagicMock()
        mock_fallback_cls.return_value = MagicMock()
        # A pod whose region comes only from AWS_REGION: boto3 resolves none.
        mock_session_cls.return_value = MagicMock(region_name=None)

        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "assumeRoleArn": "arn:aws:iam::123:role/MyRole"},
        )
        create_store_from_binding("objectstore", components_dir=components_dir)

        assert mock_s3_cls.call_args.kwargs["config"]["aws_region"] == "ap-south-1"
        # The base session carries no region; resolved_region only ever
        # reaches STS as a separate fallback session.
        session_kwargs = mock_session_cls.call_args_list[0].kwargs
        assert "region_name" not in session_kwargs


class TestS3SecretKeyRef:
    @patch("obstore.store.S3Store")
    def test_secret_key_ref_resolves_credentials(
        self, mock_s3_cls: MagicMock, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("ATLAN_AUTH_CLIENT_ID", "test-access-key")
        monkeypatch.setenv("ATLAN_AUTH_CLIENT_SECRET", "test-secret-key")

        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "objectstore"},
            "spec": {
                "type": "bindings.aws.s3",
                "metadata": [
                    {"name": "bucket", "value": "test-bucket"},
                    {"name": "region", "value": "us-east-1"},
                    {
                        "name": "accessKey",
                        "secretKeyRef": {
                            "name": "ATLAN_AUTH_CLIENT_ID",
                            "key": "ATLAN_AUTH_CLIENT_ID",
                        },
                    },
                    {
                        "name": "secretKey",
                        "secretKeyRef": {
                            "name": "ATLAN_AUTH_CLIENT_SECRET",
                            "key": "ATLAN_AUTH_CLIENT_SECRET",
                        },
                    },
                ],
            },
        }
        (components_dir / "objectstore.yaml").write_text(yaml.dump(doc))
        mock_s3_cls.return_value = MagicMock()

        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_s3_cls.call_args.kwargs["config"]
        assert config["aws_access_key_id"] == "test-access-key"
        assert config["aws_secret_access_key"] == "test-secret-key"


# ---------------------------------------------------------------------------
# endpoint_is_aws
# ---------------------------------------------------------------------------


class TestEndpointIsAws:
    """Parametrised tests for the endpoint_is_aws helper.

    The helper must correctly identify real-AWS endpoints and not raise for any
    input scheme form (https://, http://, scheme-less host:port, SDK URI forms).
    """

    @pytest.mark.parametrize(
        "endpoint",
        [
            # Standard public AWS
            "https://s3.amazonaws.com",
            "https://s3.us-east-1.amazonaws.com",
            "https://mybucket.s3.us-west-2.amazonaws.com",
            # AWS China
            "https://s3.cn-north-1.amazonaws.com.cn",
            "https://mybucket.s3.cn-northwest-1.amazonaws.com.cn",
            # FIPS / dualstack variants
            "https://s3-fips.us-east-1.amazonaws.com",
            "https://s3.dualstack.us-east-1.amazonaws.com",
            # http scheme (e.g. LocalStack)
            "http://s3.amazonaws.com",
            # Trailing root dot (FQDN form) — must not break AWS detection
            "https://s3.amazonaws.com.",
            "https://s3.cn-north-1.amazonaws.com.cn.",
            # Empty / absent endpoint → real AWS credential chain
            "",
        ],
    )
    def test_aws_endpoints_return_true(self, endpoint: str) -> None:
        assert endpoint_is_aws(endpoint) is True

    @pytest.mark.parametrize(
        "endpoint",
        [
            # Cloudflare R2
            "https://abc123.r2.cloudflarestorage.com",
            # Backblaze B2
            "https://s3.us-west-002.backblazeb2.com",
            # GCS S3-interop
            "https://storage.googleapis.com",
            # MinIO with scheme
            "http://minio:9000",
            "https://minio.example.com:9000",
            # Scheme-less host:port
            "minio.local:9000",
            # SDK-internal URI forms
            "s3://my-bucket",
            "objectstore://host",
            "adls://account.dfs.core.windows.net",
            # Ceph RADOSGW
            "https://ceph.internal.example.com",
        ],
    )
    def test_non_aws_endpoints_return_false(self, endpoint: str) -> None:
        assert endpoint_is_aws(endpoint) is False

    @pytest.mark.parametrize(
        "endpoint",
        [
            # Pathological inputs — must not raise
            "not-a-url",
            "///",
            "http://",
            ":9000",
        ],
    )
    def test_no_exception_on_pathological_input(self, endpoint: str) -> None:
        """endpoint_is_aws must never raise regardless of input form."""
        result = endpoint_is_aws(endpoint)
        assert isinstance(result, bool)


# ---------------------------------------------------------------------------
# S3 compatibility knobs (tagging, pass-through fields, storageClass)
# ---------------------------------------------------------------------------


class TestS3CompatibilityKnobs:
    """Tests for the Section-C gap fixes in _build_s3_config."""

    # --- Tagging auto-detect ------------------------------------------------

    @pytest.mark.parametrize(
        "endpoint",
        [
            "https://abc123.r2.cloudflarestorage.com",
            "https://s3.us-west-002.backblazeb2.com",
            "https://storage.googleapis.com",
            "http://minio:9000",
            "https://minio.example.com",
        ],
    )
    @patch("obstore.store.S3Store")
    def test_non_aws_endpoint_auto_disables_tagging(
        self, mock_s3_cls: MagicMock, tmp_path: Path, endpoint: str
    ) -> None:
        components_dir = _write_component(
            tmp_path / endpoint.replace("/", "_").replace(":", "_"),
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "endpoint": endpoint},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs["config"]
        assert config.get("aws_disable_tagging") == "true", (
            f"Expected disable_tagging for {endpoint!r}"
        )

    @pytest.mark.parametrize(
        "endpoint",
        [
            "",  # no endpoint → real AWS
            "https://s3.amazonaws.com",
            "https://s3.us-east-1.amazonaws.com",
            "https://s3.cn-north-1.amazonaws.com.cn",
        ],
    )
    @patch("obstore.store.S3Store")
    def test_aws_endpoint_does_not_disable_tagging(
        self, mock_s3_cls: MagicMock, tmp_path: Path, endpoint: str
    ) -> None:
        meta: dict = {"bucket": "b"}
        if endpoint:
            meta["endpoint"] = endpoint
        components_dir = _write_component(
            tmp_path / endpoint.replace("/", "_").replace(":", "_"),
            "objectstore",
            "bindings.aws.s3",
            meta,
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs.get("config") or {}
        assert "aws_disable_tagging" not in config, (
            f"Should not disable tagging for AWS endpoint {endpoint!r}"
        )

    @patch("obstore.store.S3Store")
    def test_explicit_disable_tagging_true_overrides_aws_endpoint(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        """disableTagging=true wins even on a real AWS endpoint."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "endpoint": "https://s3.amazonaws.com",
                "disableTagging": "true",
            },
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs["config"]
        assert config.get("aws_disable_tagging") == "true"

    @patch("obstore.store.S3Store")
    def test_explicit_disable_tagging_false_overrides_non_aws_auto_detect(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        """disableTagging=false wins over the non-AWS auto-detect rule."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "endpoint": "http://minio:9000", "disableTagging": "false"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs.get("config") or {}
        # Explicit false → key absent (obstore default applies)
        assert "aws_disable_tagging" not in config

    # --- Pass-through override fields --------------------------------------

    @patch("obstore.store.S3Store")
    def test_conditional_put_pass_through(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "conditionalPut": "etag"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs["config"]
        assert config.get("aws_conditional_put") == "etag"

    @patch("obstore.store.S3Store")
    def test_copy_if_not_exists_pass_through(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "copyIfNotExists": "multipart"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs["config"]
        assert config.get("aws_copy_if_not_exists") == "multipart"

    @patch("obstore.store.S3Store")
    def test_checksum_algorithm_pass_through(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "checksumAlgorithm": "SHA256"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs["config"]
        assert config.get("aws_checksum_algorithm") == "SHA256"

    @patch("obstore.store.S3Store")
    def test_sse_kms_pair_pass_through(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {
                "bucket": "b",
                "serverSideEncryption": "aws:kms",
                "sseKmsKeyId": "arn:aws:kms:us-east-1:123456789012:key/abc",
            },
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs["config"]
        assert config.get("aws_server_side_encryption") == "aws:kms"
        assert config.get("aws_sse_kms_key_id") == (
            "arn:aws:kms:us-east-1:123456789012:key/abc"
        )

    @patch("obstore.store.S3Store")
    def test_absent_override_fields_leave_config_untouched(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        """Existing configs with none of the new fields must be unchanged."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1", "accessKey": "k", "secretKey": "s"},
        )
        mock_s3_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)
        config = mock_s3_cls.call_args.kwargs.get("config") or {}
        for key in (
            "aws_conditional_put",
            "aws_copy_if_not_exists",
            "aws_checksum_algorithm",
            "aws_server_side_encryption",
            "aws_sse_kms_key_id",
            "aws_disable_tagging",
        ):
            assert key not in config, f"Unexpected key {key!r} in config"

    # --- storageClass / put attributes -------------------------------------

    @patch("obstore.store.S3Store")
    def test_storage_class_produces_put_attributes(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "storageClass": "STANDARD_IA"},
        )
        mock_s3_cls.return_value = MagicMock()
        store, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs == {"Storage-Class": "STANDARD_IA"}

    @patch("obstore.store.S3Store")
    def test_absent_storage_class_returns_none_put_attributes(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "region": "us-east-1"},
        )
        mock_s3_cls.return_value = MagicMock()
        store, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs is None

    @patch("obstore.store.S3Store")
    def test_storage_class_glacier_ir(
        self, mock_s3_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.aws.s3",
            {"bucket": "b", "storageClass": "GLACIER_IR"},
        )
        mock_s3_cls.return_value = MagicMock()
        _, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs == {"Storage-Class": "GLACIER_IR"}

    @patch("obstore.store.AzureStore")
    def test_azure_storage_class_produces_put_attributes(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "containerName": "c",
                "accountName": "acct",
                "accountKey": "key==",
                "storageClass": "Cool",
            },
        )
        mock_az_cls.return_value = MagicMock()
        _, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs == {"x-ms-access-tier": "Cool"}

    @patch("obstore.store.AzureStore")
    def test_azure_absent_storage_class_returns_none_put_attributes(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {"containerName": "c", "accountName": "acct", "accountKey": "key=="},
        )
        mock_az_cls.return_value = MagicMock()
        _, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs is None

    @patch("obstore.store.GCSStore")
    def test_gcs_storage_class_produces_put_attributes(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.gcp.bucket",
            {"bucket": "b", "storageClass": "NEARLINE"},
        )
        mock_gcs_cls.return_value = MagicMock()
        _, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs == {"X-Goog-Storage-Class": "NEARLINE"}

    @patch("obstore.store.GCSStore")
    def test_gcs_absent_storage_class_returns_none_put_attributes(
        self, mock_gcs_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.gcp.bucket",
            {"bucket": "b"},
        )
        mock_gcs_cls.return_value = MagicMock()
        _, put_attrs = create_store_from_binding_with_put_attrs(
            "objectstore", components_dir=components_dir
        )
        assert put_attrs is None


# ---------------------------------------------------------------------------
# Plain-HTTP transport warning
# ---------------------------------------------------------------------------


class TestS3PlainHttpWarning:
    """A binding that talks plain HTTP warns once, naming the binding only."""

    @pytest.mark.parametrize(
        ("meta", "reason"),
        [
            ({"bucket": "b", "endpoint": "http://minio:9000"}, "http:// endpoint"),
            ({"bucket": "b", "endpoint": "HTTP://minio:9000"}, "http:// endpoint"),
            (
                {"bucket": "b", "endpoint": "http://minio:9000", "disableSSL": "true"},
                "http:// endpoint",
            ),
        ],
    )
    @patch("obstore.store.S3Store")
    def test_warns_once_per_binding(
        self,
        mock_s3_cls: MagicMock,
        tmp_path: Path,
        meta: dict[str, str],
        reason: str,
    ) -> None:
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.aws.s3", meta
        )
        mock_s3_cls.return_value = MagicMock()
        with patch("application_sdk.storage.binding._get_logger") as get_logger:
            mock_logger = MagicMock()
            get_logger.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)
            create_store_from_binding("objectstore", components_dir=components_dir)

        plain_http = [
            c for c in mock_logger.warning.call_args_list if "plain HTTP" in c.args[0]
        ]
        assert len(plain_http) == 1
        assert plain_http[0].args[1:] == ("objectstore", reason)
        # The endpoint value never reaches the log record.
        assert "minio" not in repr(plain_http[0])
        # Behaviour is unchanged: obstore still gets allow_http.
        assert mock_s3_cls.call_args.kwargs["client_options"]["allow_http"] is True

    @pytest.mark.parametrize(
        "meta",
        [
            {"bucket": "b", "endpoint": "https://minio:9000"},
            # disableSSL only permits plain HTTP; these two still use TLS.
            {"bucket": "b", "endpoint": "https://minio:9000", "disableSSL": "true"},
            {"bucket": "b", "disableSSL": "true"},
        ],
    )
    @patch("obstore.store.S3Store")
    def test_tls_transport_does_not_warn(
        self, mock_s3_cls: MagicMock, tmp_path: Path, meta: dict[str, str]
    ) -> None:
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.aws.s3", meta
        )
        mock_s3_cls.return_value = MagicMock()
        with patch("application_sdk.storage.binding._get_logger") as get_logger:
            mock_logger = MagicMock()
            get_logger.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        assert not [
            c for c in mock_logger.warning.call_args_list if "plain HTTP" in c.args[0]
        ]
