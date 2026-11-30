"""Unit tests for CloudStore."""

import asyncio
import base64
import json
import os
import ssl
from pathlib import Path
from unittest.mock import MagicMock, patch

import obstore
import pytest
from obstore.exceptions import PermissionDeniedError, UnauthenticatedError
from obstore.store import GCSStore, LocalStore, MemoryStore

from application_sdk.storage import batch as _batch_module
from application_sdk.storage import cloud as _cloud_module
from application_sdk.storage.cloud import CloudStore, _infer_auth_type
from application_sdk.storage.errors import (
    StorageAuthError,
    StorageConfigError,
    StorageError,
    StorageGatewayAuthUnavailableError,
    StorageNotFoundError,
    StoragePermissionError,
)
from tests.unit._doubles import SiblingProbe
from tests.unit.private_stdlib import private_stdlib


def _async_return(value):
    async def _inner(*_args, **_kwargs):
        return value

    return _inner


_REAL_LOOKUP_BUCKET_REGION = _cloud_module._lookup_bucket_region


@pytest.fixture(autouse=True)
def _no_region_lookup(monkeypatch):
    monkeypatch.setattr(_cloud_module, "_lookup_bucket_region", _async_return(""))


class TestInferAuthType:
    def test_s3(self):
        assert _infer_auth_type({"s3_bucket": "my-bucket"}) == "s3"

    def test_gcs(self):
        assert _infer_auth_type({"gcs_bucket": "my-bucket"}) == "gcs"

    def test_adls_container(self):
        assert _infer_auth_type({"adls_container": "mycontainer"}) == "adls"

    def test_adls_account(self):
        assert _infer_auth_type({"storage_account_name": "myaccount"}) == "adls"

    def test_unknown(self):
        assert _infer_auth_type({}) == ""


class TestFromCredentials:
    def test_s3_explicit_auth_type(self):
        store = CloudStore.from_credentials(
            {
                "authType": "s3",
                "username": "AKID",
                "password": "secret",
                "extra": {"s3_bucket": "test-bucket", "region": "us-east-1"},
            }
        )
        assert store.provider == "s3"

    def test_s3_inferred_auth_type(self):
        store = CloudStore.from_credentials(
            {
                "username": "AKID",
                "password": "secret",
                "extra": {"s3_bucket": "test-bucket"},
            }
        )
        assert store.provider == "s3"

    def test_gcs(self):
        store = CloudStore.from_credentials(
            {
                "authType": "gcs",
                "extra": {"gcs_bucket": "test-bucket"},
            }
        )
        assert store.provider == "gcs"

    def test_adls(self):
        store = CloudStore.from_credentials(
            {
                "authType": "adls",
                "username": "client-id",
                "password": "client-secret",
                "extra": {
                    "storage_account_name": "myaccount",
                    "adls_container": "mycontainer",
                    "azure_tenant_id": "tenant-123",
                },
            }
        )
        assert store.provider == "adls"

    def test_unknown_raises(self):
        with pytest.raises(StorageConfigError, match="Cannot determine cloud provider"):
            CloudStore.from_credentials({"username": "x", "password": "y"})

    def test_s3_missing_bucket_raises(self):
        with pytest.raises(StorageConfigError, match="S3 bucket is required"):
            CloudStore.from_credentials(
                {
                    "authType": "s3",
                    "username": "AKID",
                    "password": "secret",
                    "extra": {},
                }
            )

    def test_gcs_missing_bucket_raises(self):
        with pytest.raises(StorageConfigError, match="GCS bucket is required"):
            CloudStore.from_credentials(
                {
                    "authType": "gcs",
                    "extra": {},
                }
            )

    def test_adls_missing_account_raises(self):
        with pytest.raises(
            StorageConfigError, match="Azure storage account is required"
        ):
            CloudStore.from_credentials(
                {
                    "authType": "adls",
                    "extra": {},
                }
            )

    def test_extra_as_json_string(self):
        store = CloudStore.from_credentials(
            {
                "authType": "s3",
                "username": "AKID",
                "password": "secret",
                "extra": json.dumps({"s3_bucket": "test-bucket"}),
            }
        )
        assert store.provider == "s3"

    def test_extras_key_alias(self):
        store = CloudStore.from_credentials(
            {
                "authType": "s3",
                "username": "AKID",
                "password": "secret",
                "extras": {"s3_bucket": "test-bucket"},
            }
        )
        assert store.provider == "s3"

    def test_auth_type_underscore(self):
        store = CloudStore.from_credentials(
            {
                "auth_type": "s3",
                "username": "AKID",
                "password": "secret",
                "extra": {"s3_bucket": "test-bucket"},
            }
        )
        assert store.provider == "s3"

    @patch(
        "application_sdk.storage._credential_providers._RegionFallbackStsCredentialProvider"
    )
    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("boto3.Session")
    @patch("obstore.store.S3Store")
    def test_s3_role_arn_wires_assume_role_provider(
        self,
        mock_s3_cls: MagicMock,
        mock_session_cls: MagicMock,
        mock_sts_cls: MagicMock,
        mock_fallback_cls: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """BLDX-1441: cross-account ``aws_role_arn`` with no base keys must wire
        an STS assume-role credential provider against the *user-entered* bucket.

        obstore has no static ``aws_role_arn`` config key, so stuffing it into
        ``config`` is a silent no-op — the store falls back to the pod's ambient
        (tenant) identity and can't reach the customer's cross-account bucket.
        The role must be assumed via a credential provider (as ``binding.py`` does).
        """
        monkeypatch.delenv("AWS_REGION", raising=False)
        mock_s3_cls.return_value = MagicMock()
        mock_sts_cls.return_value = MagicMock()
        mock_fallback_cls.return_value = MagicMock()
        # A pod with no ambient region: the session resolves none.
        mock_session_cls.return_value = MagicMock(region_name=None)

        store = CloudStore.from_credentials(
            {
                "authType": "s3",
                "extra": {
                    "s3_bucket": "customer-cross-account-bucket",
                    "aws_role_arn": "arn:aws:iam::222222222222:role/CrossAccount",
                    "region": "eu-south-2",
                },
            }
        )

        assert store.provider == "s3"
        # The STS assume-role provider was actually constructed (not skipped):
        # with a bucket region and no ambient region it is the endpoint-
        # fallback provider.
        mock_fallback_cls.assert_called_once()
        mock_sts_cls.assert_not_called()
        call_kwargs = mock_s3_cls.call_args.kwargs
        # The user-entered bucket is honored, not swapped for a default.
        assert call_kwargs["bucket"] == "customer-cross-account-bucket"
        # An assume-role credential provider is wired onto the store.
        assert call_kwargs.get("credential_provider") is not None
        # And the role is NOT smuggled in as an inert obstore config key.
        config = call_kwargs.get("config") or {}
        assert "aws_role_arn" not in config
        assert "aws_role_session_name" not in config
        # Region stays on the S3 store's config. It is never the base STS
        # session's region (that broke AssumeRole for opt-in regions); it is
        # a separate session tried first, then us-east-1's regional endpoint
        # (never the global one).
        assert config.get("aws_region") == "eu-south-2"
        session_calls = [c.kwargs for c in mock_session_cls.call_args_list]
        assert "region_name" not in session_calls[0]
        assert [c.get("region_name") for c in session_calls[1:]] == [
            "eu-south-2",
            "us-east-1",
        ]
        sessions = mock_fallback_cls.call_args.args[0]
        assert len(sessions) == 2

    @pytest.mark.parametrize(
        ("external_id", "expected"),
        [
            ("ext-id-123", "ext-id-123"),
            ("  ext-id-123  ", "ext-id-123"),
            ("", None),
            ("   ", None),
            (None, None),
        ],
    )
    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("boto3.Session")
    @patch("obstore.store.S3Store")
    def test_s3_role_arn_forwards_external_id(
        self,
        mock_s3_cls: MagicMock,
        mock_session_cls: MagicMock,
        mock_sts_cls: MagicMock,
        external_id: str | None,
        expected: str | None,
    ):
        """``extra.aws_external_id`` reaches the STS AssumeRole call as
        ``ExternalId``; blank values are dropped (STS rejects an empty one)."""
        extra = {
            "s3_bucket": "customer-cross-account-bucket",
            "aws_role_arn": "arn:aws:iam::222222222222:role/CrossAccount",
        }
        if external_id is not None:
            extra["aws_external_id"] = external_id

        CloudStore.from_credentials({"authType": "s3", "extra": extra})

        sts_kwargs = mock_sts_cls.call_args.kwargs
        assert sts_kwargs["RoleArn"] == "arn:aws:iam::222222222222:role/CrossAccount"
        if expected is None:
            assert "ExternalId" not in sts_kwargs
        else:
            assert sts_kwargs["ExternalId"] == expected
        config = mock_s3_cls.call_args.kwargs.get("config") or {}
        assert "aws_external_id" not in config

    @patch(
        "application_sdk.storage._credential_providers._UtcExpiryStsCredentialProvider"
    )
    @patch("obstore.store.S3Store")
    def test_s3_external_id_ignored_without_role_arn(
        self, mock_s3_cls: MagicMock, mock_sts_cls: MagicMock
    ):
        """Without a role ARN, static keys are used and no STS call is wired."""
        CloudStore.from_credentials(
            {
                "authType": "s3",
                "username": "AKID",
                "password": "secret",
                "extra": {"s3_bucket": "test-bucket", "aws_external_id": "ext-id-123"},
            }
        )

        mock_sts_cls.assert_not_called()
        call_kwargs = mock_s3_cls.call_args.kwargs
        assert call_kwargs.get("credential_provider") is None
        assert call_kwargs["config"]["aws_access_key_id"] == "AKID"
        assert "aws_external_id" not in call_kwargs["config"]

    def test_adls_account_key_auth(self):
        # Azure requires base64-encoded account keys
        fake_key = base64.b64encode(b"0" * 32).decode()
        store = CloudStore.from_credentials(
            {
                "authType": "adls",
                "password": fake_key,
                "extra": {"storage_account_name": "myaccount"},
            }
        )
        assert store.provider == "adls"

    def test_store_property(self):
        store = CloudStore.from_credentials(
            {
                "authType": "s3",
                "username": "AKID",
                "password": "secret",
                "extra": {"s3_bucket": "test-bucket"},
            }
        )
        assert store.store is not None


# ---------------------------------------------------------------------------
# Async operation tests (with real local store)
# ---------------------------------------------------------------------------


class TestSharedStoreSettings:
    """CloudStore translates into the same settings the Dapr binding does.

    Before FND-4681 CloudStore built its own obstore config: it dropped the STS
    session token on static keys and had no endpoint, allow_http, tagging or
    SSE handling, so the same credentials produced a different store here than
    through the binding.
    """

    @staticmethod
    def _s3_kwargs(credentials: dict) -> dict:
        with patch("obstore.store.S3Store") as mock_s3_cls:
            mock_s3_cls.return_value = MemoryStore()
            CloudStore.from_credentials(credentials)
        return mock_s3_cls.call_args.kwargs

    def test_static_keys_carry_the_session_token(self):
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "username": "AKID-EXAMPLE",
                "password": "secret-example",
                "token": "session-token-example",
                "extra": {"s3_bucket": "b", "region": "us-east-1"},
            }
        )
        config = kwargs["config"]
        assert config["aws_access_key_id"] == "AKID-EXAMPLE"
        assert config["aws_secret_access_key"] == "secret-example"
        assert config["aws_session_token"] == "session-token-example"

    def test_a_token_without_keys_is_not_sent(self):
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "token": "session-token-example",
                "extra": {"s3_bucket": "b", "region": "us-east-1"},
            }
        )
        assert "aws_session_token" not in kwargs["config"]

    def test_non_aws_endpoint_disables_tagging(self):
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "username": "AKID-EXAMPLE",
                "password": "secret-example",
                "extra": {
                    "s3_bucket": "b",
                    "region": "us-east-1",
                    "endpoint": "https://minio.example.com",
                    "force_path_style": True,
                },
            }
        )
        config = kwargs["config"]
        assert config["aws_endpoint"] == "https://minio.example.com"
        assert config["aws_disable_tagging"] == "true"
        assert config["aws_virtual_hosted_style_request"] == "false"
        assert "allow_http" not in kwargs["client_options"]

    @pytest.mark.parametrize(
        "credentials",
        [
            {"authType": "s3", "extra": {"s3_bucket": "b", "region": "us-east-1"}},
            {
                "authType": "adls",
                "password": base64.b64encode(b"0" * 32).decode(),
                "extra": {"storage_account_name": "acct"},
            },
        ],
        ids=["s3", "adls"],
    )
    @pytest.mark.parametrize("endpoint", ["http://minio:9000", "HTTP://minio:9000"])
    def test_plain_http_endpoint_is_refused(self, credentials, endpoint):
        """A customer credential never turns off TLS: an http:// endpoint
        would send keys and data in cleartext."""
        credentials = {
            **credentials,
            "extra": {**credentials["extra"], "endpoint": endpoint},
        }
        with pytest.raises(StorageConfigError, match="https://"):
            CloudStore.from_credentials(credentials)

    def test_tls_opt_outs_in_extra_are_ignored(self):
        """``allow_http`` / ``allow_invalid_certificates`` are not CloudStore
        options: TLS with certificate checks always applies."""
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "extra": {
                    "s3_bucket": "b",
                    "region": "us-east-1",
                    "allow_http": "true",
                    "allow_invalid_certificates": True,
                },
            }
        )
        assert "allow_http" not in kwargs["client_options"]
        assert "allow_invalid_certificates" not in kwargs["client_options"]

    def test_explicit_disable_tagging_false_wins_over_auto_detect(self):
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "extra": {
                    "s3_bucket": "b",
                    "region": "us-east-1",
                    "endpoint": "https://minio.example.com",
                    "disable_tagging": "false",
                },
            }
        )
        assert "aws_disable_tagging" not in kwargs["config"]
        assert "allow_http" not in kwargs["client_options"]

    def test_server_side_encryption_passes_through(self):
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "extra": {
                    "s3_bucket": "b",
                    "region": "us-east-1",
                    "server_side_encryption": "aws:kms",
                    "sse_kms_key_id": "kms-key-example",
                },
            }
        )
        config = kwargs["config"]
        assert config["aws_server_side_encryption"] == "aws:kms"
        assert config["aws_sse_kms_key_id"] == "kms-key-example"

    def test_custom_endpoint_skips_the_bucket_region_lookup(self, monkeypatch):
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT", raising=False)
        assert _cloud_module._needs_region_lookup({"s3_bucket": "b"})
        assert not _cloud_module._needs_region_lookup(
            {"s3_bucket": "b", "endpoint": "https://minio.example.com"}
        )

    @pytest.mark.parametrize(
        "endpoint",
        [
            "https://s3.us-west-2.amazonaws.com",
            "https://s3.cn-north-1.amazonaws.com.cn",
        ],
    )
    def test_aws_endpoint_keeps_the_bucket_region_lookup(self, monkeypatch, endpoint):
        """An AWS endpoint is still AWS S3: a bucket in another region needs
        its own region to sign, so the lookup must still run."""
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT", raising=False)
        assert _cloud_module._needs_region_lookup(
            {"s3_bucket": "b", "endpoint": endpoint}
        )

    def test_partial_static_keys_warn_and_fall_back_to_ambient(self):
        with patch.object(_cloud_module, "_log") as mock_log:
            kwargs = self._s3_kwargs(
                {
                    "authType": "s3",
                    "username": "AKID-EXAMPLE",
                    "token": "session-token-example",
                    "extra": {"s3_bucket": "b", "region": "us-east-1"},
                }
            )
        config = kwargs["config"] or {}
        assert "aws_access_key_id" not in config
        assert "aws_session_token" not in config
        assert "only one was set" in mock_log.return_value.warning.call_args.args[0]

    def test_remaining_s3_knobs_pass_through(self):
        kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "extra": {
                    "s3_bucket": "b",
                    "region": "us-east-1",
                    "endpoint": "https://minio.example.com",
                    "conditional_put": "etag",
                    "copy_if_not_exists": "header:x-copy:true",
                    "checksum_algorithm": "SHA256",
                },
            }
        )
        config = kwargs["config"]
        assert config["aws_conditional_put"] == "etag"
        assert config["aws_copy_if_not_exists"] == "header:x-copy:true"
        assert config["aws_checksum_algorithm"] == "SHA256"

    def test_knobs_default_off(self):
        kwargs = self._s3_kwargs(
            {"authType": "s3", "extra": {"s3_bucket": "b", "region": "us-east-1"}}
        )
        config = kwargs["config"] or {}
        for key in (
            "aws_conditional_put",
            "aws_copy_if_not_exists",
            "aws_checksum_algorithm",
        ):
            assert key not in config

    @staticmethod
    def _gcs_kwargs(credentials: dict) -> dict:
        with (
            patch("obstore.store.GCSStore") as mock_gcs_cls,
            patch(
                "application_sdk.storage._credential_providers.make_gcs_adc_provider"
            ) as mock_adc,
        ):
            mock_gcs_cls.return_value = MemoryStore()
            mock_adc.return_value = "adc-provider"
            CloudStore.from_credentials(credentials)
        return mock_gcs_cls.call_args.kwargs

    def test_gcs_without_key_uses_the_wif_provider(self, monkeypatch, tmp_path):
        """Keyless GCS on a Workload Identity Federation ADC file gets the
        google-auth provider, as the binding does; obstore can't parse it."""
        adc = tmp_path / "adc.json"
        adc.write_text(json.dumps({"type": "external_account"}))
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
        kwargs = self._gcs_kwargs({"authType": "gcs", "extra": {"gcs_bucket": "b"}})
        assert kwargs["config"] is None
        assert kwargs["credential_provider"] == "adc-provider"

    def test_gcs_with_key_or_plain_adc_gets_no_provider(self, monkeypatch, tmp_path):
        adc = tmp_path / "adc.json"
        adc.write_text(json.dumps({"type": "external_account"}))
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
        keyed = self._gcs_kwargs(
            {
                "authType": "gcs",
                "password": '{"type":"service_account"}',
                "extra": {"gcs_bucket": "b"},
            }
        )
        assert "credential_provider" not in keyed

        adc.write_text(json.dumps({"type": "service_account"}))
        plain = self._gcs_kwargs({"authType": "gcs", "extra": {"gcs_bucket": "b"}})
        assert "credential_provider" not in plain

    def test_adls_endpoint_reaches_the_store(self):
        fake_key = base64.b64encode(b"0" * 32).decode()
        with patch("obstore.store.AzureStore") as mock_az_cls:
            mock_az_cls.return_value = MemoryStore()
            CloudStore.from_credentials(
                {
                    "authType": "adls",
                    "password": fake_key,
                    "extra": {
                        "storage_account_name": "acct",
                        "endpoint": "https://azurite.example.com/acct",
                    },
                }
            )
        kwargs = mock_az_cls.call_args.kwargs
        assert kwargs["config"]["azure_storage_endpoint"] == (
            "https://azurite.example.com/acct"
        )
        assert "allow_http" not in kwargs["client_options"]

    def test_binding_and_cloudstore_build_the_same_s3_store(self, tmp_path):
        """The same S3 credentials give one obstore config on both paths."""
        import yaml

        from application_sdk.storage.binding import create_store_from_binding

        meta = {
            "bucket": "b",
            "region": "eu-west-1",
            "endpoint": "https://minio.example.com",
            "accessKey": "AKID-EXAMPLE",
            "secretKey": "secret-example",
            "sessionToken": "session-token-example",
            "serverSideEncryption": "AES256",
        }
        components = tmp_path / "components"
        components.mkdir()
        (components / "objectstore.yaml").write_text(
            yaml.dump(
                {
                    "apiVersion": "dapr.io/v1alpha1",
                    "kind": "Component",
                    "metadata": {"name": "objectstore"},
                    "spec": {
                        "type": "bindings.aws.s3",
                        "metadata": [{"name": k, "value": v} for k, v in meta.items()],
                    },
                }
            )
        )
        with patch("obstore.store.S3Store") as mock_s3_cls:
            mock_s3_cls.return_value = MemoryStore()
            create_store_from_binding("objectstore", components_dir=components)
        binding_kwargs = mock_s3_cls.call_args.kwargs

        cloud_kwargs = self._s3_kwargs(
            {
                "authType": "s3",
                "username": "AKID-EXAMPLE",
                "password": "secret-example",
                "token": "session-token-example",
                "extra": {
                    "s3_bucket": "b",
                    "region": "eu-west-1",
                    "endpoint": "https://minio.example.com",
                    "server_side_encryption": "AES256",
                },
            }
        )

        assert cloud_kwargs["bucket"] == binding_kwargs["bucket"]
        assert cloud_kwargs["config"] == binding_kwargs["config"]
        # Only the Dapr-parity User-Agent differs, by design.
        binding_opts = dict(binding_kwargs["client_options"])
        cloud_opts = dict(cloud_kwargs["client_options"])
        binding_opts.pop("user_agent")
        cloud_opts.pop("user_agent")
        assert cloud_opts == binding_opts


class TestCloudStoreOps:
    """Unit tests for async operations using a local store."""

    def _make_store(self, tmp_path: Path) -> CloudStore:
        store_root = tmp_path / "bucket"
        store_root.mkdir()
        return CloudStore(LocalStore(prefix=str(store_root)), provider="local")

    async def test_get_bytes_not_found(self, tmp_path):
        store = self._make_store(tmp_path)
        with pytest.raises(StorageNotFoundError):
            await store.get_bytes("nonexistent.txt")

    async def test_upload_and_get_bytes_roundtrip(self, tmp_path):
        store = self._make_store(tmp_path)
        await store.upload_bytes("test.txt", b"hello")
        data = await store.get_bytes("test.txt")
        assert data == b"hello"

    async def test_upload_writes_no_sidecar(self, tmp_path):
        """Routing through ``upload_file`` must not drag the sidecar protocol
        onto an external bucket: the customer's store gains only the object
        they asked for."""
        store = self._make_store(tmp_path)
        local = tmp_path / "payload.bin"
        local.write_bytes(b"0123456789")
        await store.upload(local, "artifacts/payload.bin")
        assert await store.list(prefix="artifacts") == ["artifacts/payload.bin"]

    async def test_upload_detects_local_truncation_mid_read(self, tmp_path):
        """A file truncated under the reader leaves a prefix of the intended
        artifact in the customer's bucket — that must not report success
        (FND-306). This is the guarantee routing through the shared primitive
        buys; it fails if ``upload`` ever streams directly again."""
        from application_sdk.storage.errors import StorageIntegrityError

        store = self._make_store(tmp_path)
        local = tmp_path / "big.bin"
        local.write_bytes(b"x" * 4096)

        real_open = Path.open

        def truncating_open(self, *args, **kwargs):
            handle = real_open(self, *args, **kwargs)
            with open(self, "r+b") as trunc:
                trunc.truncate(16)
            return handle

        with (
            patch.object(Path, "open", truncating_open),
            pytest.raises(StorageIntegrityError) as exc,
        ):
            await store.upload(local, "artifacts/big.bin")
        assert exc.value.check == "local_size"
        assert exc.value.effective_retryable is False

    async def test_upload_detects_object_dropped_by_the_store(self, tmp_path):
        """A backend that reports success but persists nothing must not pass
        silently on an external bucket either."""
        store = self._make_store(tmp_path)
        local = tmp_path / "payload.bin"
        local.write_bytes(b"0123456789")

        # The readback confirms a HEAD miss with a parent listing, so both
        # must come up empty.
        with (
            patch(
                "application_sdk.storage.ops.get_file_meta",
                new=_async_return(None),
            ),
            patch(
                "application_sdk.storage._ops_listing._list_items",
                new=_async_return([]),
            ),
            pytest.raises(StorageError, match="absent from the store"),
        ):
            await store.upload(local, "artifacts/payload.bin")

    async def test_upload_detects_short_readback(self, tmp_path):
        store = self._make_store(tmp_path)
        local = tmp_path / "payload.bin"
        local.write_bytes(b"0123456789")

        with (
            patch(
                "application_sdk.storage.ops.get_file_meta",
                new=_async_return((4, "etag")),
            ),
            pytest.raises(StorageError, match="Incomplete upload"),
        ):
            await store.upload(local, "artifacts/payload.bin")

    async def test_list_empty_prefix(self, tmp_path):
        store = self._make_store(tmp_path)
        keys = await store.list(prefix="nothing")
        assert keys == []

    async def test_download_empty_prefix_raises(self, tmp_path):
        store = self._make_store(tmp_path)
        with pytest.raises(StorageError, match="No files found"):
            await store.download(prefix="empty", output_dir=tmp_path / "out")

    async def test_download_prefix_skips_childless_folder_marker(self, tmp_path):
        import obstore

        store = CloudStore(MemoryStore(), provider="memory")
        await store.upload_bytes("dump/base/result.json", b"{}")
        await store.upload_bytes("dump/zero.json", b"")
        real_list = obstore.list

        async def _list(raw, prefix=None, **kwargs):
            async for batch in real_list(raw, prefix=prefix, **kwargs):
                yield batch
            yield [{"path": "dump/empty", "size": 0, "e_tag": None}]

        out = tmp_path / "out"
        with patch.object(obstore, "list", _list):
            assert await store.list("dump") == [
                "dump/base/result.json",
                "dump/zero.json",
            ]
            paths = await store.download(prefix="dump", output_dir=out)
        assert sorted(p.relative_to(out).as_posix() for p in paths) == [
            "base/result.json",
            "zero.json",
        ]

    async def test_download_empty_prefix_preserves_subdirectories(self, tmp_path):
        """A whole-bucket download (prefix="") must not flatten same-named files
        from different subdirectories onto one path.

        Regression test: list_prefix is "" for prefix="", and obj_key.startswith("")
        is always True, so each key's full path — not just its basename — must be
        kept. Before the fix, an `and list_prefix` guard forced every object here
        onto the basename-only branch, so both manifest.json files below clobbered
        onto a single downloaded file.
        """
        store = self._make_store(tmp_path)
        await store.upload_bytes("client-a/manifest.json", b"client-a-manifest")
        await store.upload_bytes("client-b/manifest.json", b"client-b-manifest")

        out = tmp_path / "out"
        downloaded = await store.download(prefix="", output_dir=out)

        assert len(downloaded) == 2
        contents = {p.read_bytes() for p in downloaded}
        assert contents == {b"client-a-manifest", b"client-b-manifest"}

    async def test_path_traversal_guard_exists(self, tmp_path):
        """Verify the path traversal guard is in the download code path.

        obstore itself rejects '../' in keys at the protocol level, so
        we verify the SDK guard exists as defense-in-depth by checking
        that resolved paths are validated against the output directory.
        """
        store = self._make_store(tmp_path)
        await store.upload_bytes("safe/file.txt", b"ok")

        # Normal download works
        out = tmp_path / "out"
        files = await store.download(prefix="safe", output_dir=out)
        assert len(files) == 1
        # Verify the downloaded file is inside output dir
        assert files[0].resolve().is_relative_to(out.resolve())

    async def test_upload_dir_roundtrip(self, tmp_path):
        store = self._make_store(tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_text("aaa")
        sub = src / "sub"
        sub.mkdir()
        (sub / "b.txt").write_text("bbb")
        # Create symlink — should be skipped
        (src / "link.txt").symlink_to(src / "a.txt")

        keys = await store.upload_dir(src, prefix="up")
        assert len(keys) == 2  # symlink skipped
        assert any("a.txt" in k for k in keys)
        assert any("b.txt" in k for k in keys)

    async def test_download_key_and_prefix_mutual_exclusion(self, tmp_path):
        store = self._make_store(tmp_path)
        with pytest.raises(StorageConfigError, match="not both"):
            await store.download(
                key="file.txt", prefix="dir/", output_dir=tmp_path / "out"
            )

    async def test_suffix_filter_case_insensitive(self, tmp_path):
        """Suffix filter matches regardless of case (.JSON matches .json filter)."""
        store = self._make_store(tmp_path)
        await store.upload_bytes("data/upper.JSON", b"upper")
        await store.upload_bytes("data/lower.json", b"lower")
        await store.upload_bytes("data/skip.txt", b"skip")

        keys = await store.list(prefix="data", suffix=".json")
        assert len(keys) == 2  # both .JSON and .json matched
        assert all(".json" in k.lower() for k in keys)

    async def test_invalid_extra_json_raises(self, tmp_path):
        with pytest.raises(StorageConfigError, match="Invalid JSON"):
            CloudStore.from_credentials(
                {
                    "authType": "s3",
                    "extra": "not-valid-json{{{",
                }
            )

    async def test_upload_nonexistent_file_raises(self, tmp_path):
        store = self._make_store(tmp_path)
        with pytest.raises(StorageError):
            await store.upload(tmp_path / "does-not-exist.txt", "key.txt")

    async def test_list_excludes_zero_byte_directory_markers(self):
        # MemoryStore is a flat key-value store, so "data/run" and
        # "data/run/file.json" can coexist — matching what GCS returns after
        # obstore strips the trailing slash from the "data/run/" marker.

        store = CloudStore(MemoryStore(), provider="memory")
        await store.upload_bytes("data/run/file.json", b"{}")
        await store.upload_bytes("data/run", b"")  # GCS directory marker

        keys = await store.list(prefix="data")
        assert "data/run/file.json" in keys
        assert "data/run" not in keys
        assert len(keys) == 1

    async def test_large_file_download_streaming(self, tmp_path):
        """download(key=) streams a multi-chunk payload without buffering the whole object."""
        store = self._make_store(tmp_path)
        content = b"x" * (12 * 1024 * 1024)  # 12 MiB — exceeds default 10 MiB chunk
        await store.upload_bytes("large.bin", content)

        out = tmp_path / "out"
        files = await store.download(key="large.bin", output_dir=out)

        assert len(files) == 1
        assert files[0].read_bytes() == content


# ---------------------------------------------------------------------------
# Log-format regression: "Downloaded", "Uploaded", "Listing" must include the
# storage path / size in the message *body* so an SRE running ``kubectl logs``
# can grep without first having to query OTLP attributes.  An earlier revision
# of this PR used structured-only kwargs (e.g. ``info("Downloaded",
# storage_path=key)``) which left the body as just ``"Downloaded"``.
# ---------------------------------------------------------------------------


class TestCloudStoreLogMessageFormat:
    """Pin the message-body content for the four cloud.py log sites.

    cloud.py routes through ``get_logger()`` which uses loguru sinks — pytest's
    ``caplog`` only captures stdlib logging, so we patch ``_log()`` and inspect
    the call args directly.  We're verifying message-body shape, not delivery.
    """

    def _make_store(self, tmp_path: Path) -> CloudStore:
        store_root = tmp_path / "bucket"
        store_root.mkdir()
        return CloudStore(LocalStore(prefix=str(store_root)), provider="local")

    @staticmethod
    def _info_calls(spy):
        """Return the positional message-format strings passed to ``info()``."""
        return [
            call.args[0] for call in spy.return_value.info.call_args_list if call.args
        ]

    @staticmethod
    def _info_call_args(spy):
        """Return the (msg, *positional_args) tuples for each info() call."""
        return [
            tuple(call.args)
            for call in spy.return_value.info.call_args_list
            if call.args
        ]

    async def test_upload_log_message_inlines_key_and_size(self, tmp_path) -> None:
        from unittest.mock import patch

        store = self._make_store(tmp_path)
        local = tmp_path / "payload.bin"
        local.write_bytes(b"hello world")
        with patch("application_sdk.storage.cloud._log") as spy:
            await store.upload(local, "artifacts/payload.bin")
        # %-style: ("Uploaded key=%s bytes=%d", key, size)
        triples = [args for args in self._info_call_args(spy) if "Uploaded" in args[0]]
        assert any(
            "key=%s" in args[0]
            and "bytes=%d" in args[0]
            and args[1:] == ("artifacts/payload.bin", 11)
            for args in triples
        ), f"Uploaded line did not inline key+size, got: {triples}"

    async def test_download_single_log_message_inlines_key_and_local_path(
        self, tmp_path
    ) -> None:
        from unittest.mock import patch

        store = self._make_store(tmp_path)
        await store.upload_bytes("artifacts/x.bin", b"data")
        out = tmp_path / "out"
        with patch("application_sdk.storage.cloud._log") as spy:
            await store.download(key="artifacts/x.bin", output_dir=out)
        triples = [
            args for args in self._info_call_args(spy) if "Downloaded" in args[0]
        ]
        assert any(
            "key=%s" in args[0]
            and "local_path=%s" in args[0]
            and args[1] == "artifacts/x.bin"
            for args in triples
        ), f"Downloaded line did not inline key+local_path, got: {triples}"

    async def test_download_prefix_log_messages_inline_prefix_and_count(
        self, tmp_path
    ) -> None:
        from unittest.mock import patch

        store = self._make_store(tmp_path)
        await store.upload_bytes("dir/a.bin", b"a")
        await store.upload_bytes("dir/b.bin", b"bb")
        out = tmp_path / "out"
        with patch("application_sdk.storage.cloud._log") as spy:
            await store.download(prefix="dir", output_dir=out)
        formats = self._info_calls(spy)
        assert any("Listing objects under prefix=%s" in fmt for fmt in formats), (
            f"Listing line did not use %-style prefix, got: {formats}"
        )
        assert any("Downloaded %d files from prefix=%s" in fmt for fmt in formats), (
            f"Downloaded-N line did not use %-style, got: {formats}"
        )

    async def test_large_file_upload_streaming(self, tmp_path):
        """upload() streams a multi-chunk local file without reading it all into memory."""
        store = self._make_store(tmp_path)
        content = b"y" * (12 * 1024 * 1024)  # 12 MiB
        src = tmp_path / "large.bin"
        src.write_bytes(content)

        size = await store.upload(src, "large.bin")

        assert size == len(content)
        stored = await store.get_bytes("large.bin")
        assert stored == content

    async def test_streaming_prefix_download_multi_file(self, tmp_path):
        """download(prefix=) streams all matching files and preserves path-traversal guard."""
        store = self._make_store(tmp_path)
        files_in = {
            "batch/a.json": b'{"a":1}',
            "batch/sub/b.json": b'{"b":2}',
            "batch/c.txt": b"c",
        }
        for key, data in files_in.items():
            await store.upload_bytes(key, data)

        out = tmp_path / "out"
        downloaded = await store.download(prefix="batch", output_dir=out)

        assert len(downloaded) == 3
        for path in downloaded:
            assert path.resolve().is_relative_to(out.resolve())
        contents = {p.read_bytes() for p in downloaded}
        assert contents == set(files_in.values())


class TestCloudStorePutAttributes:
    """storageClass in extra is forwarded as a put attribute on every write."""

    async def test_from_credentials_s3_storage_class_passed_to_upload(
        self, tmp_path
    ) -> None:
        """from_credentials with storageClass → upload() calls open_writer_async with attributes."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        mock_writer = AsyncMock()
        mock_writer.__aenter__ = AsyncMock(return_value=mock_writer)
        mock_writer.__aexit__ = AsyncMock(return_value=False)

        src = tmp_path / "f.bin"
        src.write_bytes(b"hello")

        with (
            patch("application_sdk.storage.cloud._create_s3_store") as mock_create,
            patch(
                "obstore.open_writer_async", return_value=mock_writer
            ) as mock_writer_call,
            # The post-upload integrity readback would call head_async on the
            # mocked store; stub it out — attribute forwarding is what's under
            # test here, not the FND-306 readback (covered in test_integrity).
            patch(
                "application_sdk.storage.ops.get_file_meta",
                new=_async_return((5, "etag")),
            ),
        ):
            mock_store = MagicMock()
            put_attrs = {"Storage-Class": "STANDARD_IA"}
            mock_create.return_value = (mock_store, put_attrs)

            cs = CloudStore.from_credentials(
                {
                    "authType": "s3",
                    "username": "KEY",
                    "password": "SECRET",
                    "extra": {"s3_bucket": "b", "storageClass": "STANDARD_IA"},
                }
            )
            await cs.upload(src, "out/f.bin")

        _call_kwargs = mock_writer_call.call_args
        assert _call_kwargs.kwargs.get("attributes") == put_attrs or (
            len(_call_kwargs.args) > 2 and _call_kwargs.args[2] == put_attrs
        ), f"attributes not forwarded; call was {_call_kwargs}"

    async def test_from_credentials_s3_storage_class_passed_to_upload_bytes(
        self,
    ) -> None:
        """from_credentials with storageClass → upload_bytes() writes with the attributes."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        seen: list[dict[str, object]] = []

        class _Writer:
            def __init__(self, *_a, **kwargs):
                seen.append(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_e):
                return None

            async def write(self, buffer):
                return len(buffer)

        with (
            patch("application_sdk.storage.cloud._create_s3_store") as mock_create,
            patch("obstore.open_writer_async", _Writer),
            # The post-write readback HEAD the shared primitive runs.
            patch(
                "obstore.head_async",
                new_callable=AsyncMock,
                return_value={"size": 5, "e_tag": None},
            ),
        ):
            mock_store = MagicMock()
            put_attrs = {"Storage-Class": "STANDARD_IA"}
            mock_create.return_value = (mock_store, put_attrs)

            cs = CloudStore.from_credentials(
                {
                    "authType": "s3",
                    "username": "KEY",
                    "password": "SECRET",
                    "extra": {"s3_bucket": "b", "storageClass": "STANDARD_IA"},
                }
            )
            await cs.upload_bytes("out/f.bin", b"hello")

        assert len(seen) == 1
        assert seen[0].get("attributes") == put_attrs

    def test_from_credentials_s3_no_storage_class_gives_none_put_attrs(self) -> None:
        """When storageClass is absent, _put_attributes is None."""
        from unittest.mock import MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        with patch("application_sdk.storage.cloud._create_s3_store") as mock_create:
            mock_create.return_value = (MagicMock(), None)
            cs = CloudStore.from_credentials(
                {
                    "authType": "s3",
                    "username": "K",
                    "password": "S",
                    "extra": {"s3_bucket": "b"},
                }
            )

        assert cs._put_attributes is None

    def test_from_credentials_gcs_storage_class_put_attrs(self) -> None:
        """storageClass in extra is forwarded as X-Goog-Storage-Class put attribute for GCS."""
        from unittest.mock import MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        with patch("application_sdk.storage.cloud._create_gcs_store") as mock_create:
            put_attrs = {"X-Goog-Storage-Class": "NEARLINE"}
            mock_create.return_value = (MagicMock(), put_attrs)
            cs = CloudStore.from_credentials(
                {
                    "authType": "gcs",
                    "extra": {"gcs_bucket": "b", "storageClass": "NEARLINE"},
                }
            )

        assert cs._put_attributes == {"X-Goog-Storage-Class": "NEARLINE"}

    def test_from_credentials_gcs_no_storage_class_gives_none_put_attrs(self) -> None:
        """When storageClass is absent on GCS, _put_attributes is None."""
        from unittest.mock import MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        with patch("application_sdk.storage.cloud._create_gcs_store") as mock_create:
            mock_create.return_value = (MagicMock(), None)
            cs = CloudStore.from_credentials(
                {"authType": "gcs", "extra": {"gcs_bucket": "b"}}
            )

        assert cs._put_attributes is None

    def test_from_credentials_azure_storage_class_put_attrs(self) -> None:
        """storageClass in extra is forwarded as x-ms-access-tier put attribute for Azure."""
        from unittest.mock import MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        with patch("application_sdk.storage.cloud._create_azure_store") as mock_create:
            put_attrs = {"x-ms-access-tier": "Cool"}
            mock_create.return_value = (MagicMock(), put_attrs)
            cs = CloudStore.from_credentials(
                {
                    "authType": "adls",
                    "password": "key==",
                    "extra": {
                        "storage_account_name": "acct",
                        "storageClass": "Cool",
                    },
                }
            )

        assert cs._put_attributes == {"x-ms-access-tier": "Cool"}

    def test_from_credentials_azure_no_storage_class_gives_none_put_attrs(self) -> None:
        """When storageClass is absent on Azure, _put_attributes is None."""
        from unittest.mock import MagicMock, patch

        from application_sdk.storage.cloud import CloudStore

        with patch("application_sdk.storage.cloud._create_azure_store") as mock_create:
            mock_create.return_value = (MagicMock(), None)
            cs = CloudStore.from_credentials(
                {
                    "authType": "adls",
                    "password": "key==",
                    "extra": {"storage_account_name": "acct"},
                }
            )

        assert cs._put_attributes is None


class TestS3RegionLookup:
    @staticmethod
    def _stub_head(monkeypatch, *, headers=None, error=None, by_host=None):
        import httpx

        seen: dict = {"urls": []}

        async def _head(_self, url, **kwargs):
            seen["urls"].append(url)
            seen.update(url=url, **kwargs)
            if error is not None:
                raise error
            if by_host is not None:
                return httpx.Response(200, headers=by_host.get(url.split("/")[2], {}))
            return httpx.Response(200, headers=headers or {})

        monkeypatch.setattr(httpx.AsyncClient, "head", _head)
        return seen

    @pytest.mark.parametrize(
        ("headers", "expected", "urls"),
        [
            (
                {"x-amz-bucket-region": "us-west-2"},
                "us-west-2",
                ["https://s3.amazonaws.com/my.bucket"],
            ),
            (
                {},
                "",
                [
                    "https://s3.amazonaws.com/my.bucket",
                    "https://s3.cn-north-1.amazonaws.com.cn/my.bucket",
                ],
            ),
        ],
    )
    async def test_lookup_reads_region_header(
        self, monkeypatch, headers, expected, urls
    ):
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        seen = self._stub_head(monkeypatch, headers=headers)
        assert await _REAL_LOOKUP_BUCKET_REGION("my.bucket") == expected
        assert seen["urls"] == urls
        assert seen["follow_redirects"] is False

    @pytest.mark.parametrize(
        ("env", "region_host", "expected"),
        [
            ({}, "s3.cn-north-1.amazonaws.com.cn", "cn-northwest-1"),
            (
                {"AWS_REGION": "us-east-1"},
                "s3.cn-north-1.amazonaws.com.cn",
                "cn-north-1",
            ),
            ({"AWS_REGION": "cn-north-1"}, "s3.amazonaws.com", "eu-west-1"),
        ],
    )
    async def test_lookup_falls_back_to_other_partition(
        self, monkeypatch, env, region_host, expected
    ):
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        seen = self._stub_head(
            monkeypatch,
            by_host={region_host: {"x-amz-bucket-region": expected}},
        )
        assert await _REAL_LOOKUP_BUCKET_REGION("b") == expected
        assert len(seen["urls"]) == 2
        assert seen["urls"][-1] == f"https://{region_host}/b"

    @pytest.mark.parametrize(
        "error", [OSError("unreachable"), RuntimeError("socket blocked")]
    )
    async def test_lookup_failure_returns_empty(self, monkeypatch, error):
        import httpx

        seen = self._stub_head(
            monkeypatch,
            error=httpx.ConnectError("unreachable")
            if isinstance(error, OSError)
            else error,
        )
        assert await _REAL_LOOKUP_BUCKET_REGION("b") == ""
        assert len(seen["urls"]) == 1

    @staticmethod
    def _regions_built(monkeypatch):
        from application_sdk import _obstore_config

        built: list[str | None] = []

        def _make(settings, **_kwargs):
            built.append(settings.region or None)
            return MemoryStore()

        monkeypatch.setattr(_obstore_config, "build_s3_store", _make)
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT", raising=False)
        return built

    async def test_blank_region_rebuilds_store_once_with_bucket_region(
        self, monkeypatch
    ):
        import asyncio

        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)

        async def _slow_lookup(_bucket):
            await asyncio.sleep(0)
            return "us-west-2"

        lookup = MagicMock(side_effect=_slow_lookup)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        await asyncio.gather(store.list("x"), store.list("y"))
        assert built == [None, "us-west-2"]
        lookup.assert_called_once_with("b")

    async def test_explicit_region_skips_lookup(self, monkeypatch):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        lookup = MagicMock(side_effect=_async_return("us-west-2"))
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b", "region": "eu-west-1"}}
        )
        await store.list("x")
        assert built == ["eu-west-1"]
        lookup.assert_not_called()

    async def test_custom_endpoint_skips_lookup(self, monkeypatch):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:9000")
        lookup = MagicMock(side_effect=_async_return("us-west-2"))
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        await store.list("x")
        assert built == [None]
        lookup.assert_not_called()

    async def test_failed_lookup_keeps_store(self, monkeypatch):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", _async_return(""))
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        before = store.store
        await store.list("x")
        assert built == [None]
        assert store.store is before

    @pytest.mark.parametrize(
        "call",
        [
            lambda store, tmp: store.get_bytes("k"),
            lambda store, tmp: store.download(prefix="p", output_dir=tmp / "out"),
            lambda store, tmp: store.list("p"),
            lambda store, tmp: store.upload(tmp / "f.bin", "k"),
            lambda store, tmp: store.upload_bytes("k", b"x"),
            lambda store, tmp: store.upload_dir(tmp / "d", "p"),
        ],
        ids=["get_bytes", "download", "list", "upload", "upload_bytes", "upload_dir"],
    )
    async def test_every_entry_point_resolves_region_first(
        self, monkeypatch, tmp_path, call
    ):
        from application_sdk.storage import cloud

        built = self._regions_built(monkeypatch)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", _async_return("us-west-2"))
        (tmp_path / "f.bin").write_bytes(b"x")
        (tmp_path / "d").mkdir()
        (tmp_path / "d" / "g.bin").write_bytes(b"y")
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        try:
            await call(store, tmp_path)
        except StorageError:
            pass
        assert built == [None, "us-west-2"]

    @pytest.mark.parametrize(
        ("env", "hosts"),
        [
            (
                {"AWS_REGION": "eu-west-1"},
                ["s3.eu-west-1.amazonaws.com", "s3.cn-north-1.amazonaws.com.cn"],
            ),
            (
                {"AWS_DEFAULT_REGION": "ap-south-1"},
                ["s3.ap-south-1.amazonaws.com", "s3.cn-north-1.amazonaws.com.cn"],
            ),
            (
                {"AWS_REGION": "cn-northwest-1"},
                ["s3.cn-northwest-1.amazonaws.com.cn", "s3.amazonaws.com"],
            ),
            ({}, ["s3.amazonaws.com", "s3.cn-north-1.amazonaws.com.cn"]),
        ],
    )
    def test_lookup_uses_ambient_regional_endpoint(self, monkeypatch, env, hosts):
        from application_sdk.storage import cloud

        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert cloud._region_lookup_hosts() == hosts

    async def test_lookup_caps_each_head_at_the_total_timeout(self, monkeypatch):
        """httpx's scalar timeout is per read; a HEAD that never completes is
        still cut off at the lookup timeout, and the lookup gives up."""
        import httpx

        from application_sdk.storage import cloud

        monkeypatch.setattr(cloud, "_S3_REGION_LOOKUP_TIMEOUT_SECONDS", 0.05)
        heads: list[str] = []

        async def _hang(_self, url, **_kwargs):
            heads.append(url)
            await asyncio.Event().wait()

        monkeypatch.setattr(httpx.AsyncClient, "head", _hang)
        assert await asyncio.wait_for(_REAL_LOOKUP_BUCKET_REGION("b"), 5) == ""
        assert len(heads) == 1

    async def test_lookup_uses_sdk_ssl_context_and_proxy_env(self, monkeypatch):
        """The SDK TLS context, and the proxy from ``_proxy`` per lookup host:
        ``NO_PROXY`` applies to each host, and httpx's ``trust_env`` (which
        also reads OS proxy settings) is off."""
        import httpx

        from application_sdk.clients import ssl_utils

        # Unset every spelling first: Windows env names are case-insensitive,
        # so deleting NO_PROXY after setting no_proxy would delete both.
        for scheme in ("HTTPS", "HTTP", "ALL", "NO"):
            monkeypatch.delenv(f"{scheme}_PROXY", raising=False)
            monkeypatch.delenv(f"{scheme.lower()}_proxy", raising=False)
        monkeypatch.delenv("AWS_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("https_proxy", "http://proxy.internal:3128")
        monkeypatch.setenv("no_proxy", "amazonaws.com.cn")
        sentinel = ssl.create_default_context()
        monkeypatch.setattr(ssl_utils, "get_ssl_context", lambda: sentinel)
        clients: list[dict] = []
        real_init = httpx.AsyncClient.__init__

        def _init(self, **kwargs):
            clients.append(kwargs)
            real_init(self, **{**kwargs, "verify": True})

        monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)
        self._stub_head(monkeypatch, headers={})
        await _REAL_LOOKUP_BUCKET_REGION("b")
        assert [c["proxy"] for c in clients] == ["http://proxy.internal:3128", None]
        for client_kwargs in clients:
            assert client_kwargs["verify"] is sentinel
            assert client_kwargs["trust_env"] is False
            assert client_kwargs["timeout"] == 10.0

    async def test_lookup_keeps_ssl_cert_file_trust(self, monkeypatch):
        """httpx's ``trust_env`` is off for the lookup, but a CA bundle in
        ``SSL_CERT_FILE`` is still trusted: the context is built with
        ``trust_env=True`` from the SDK's own verify setting."""
        import httpx

        from application_sdk.clients import ssl_utils

        monkeypatch.setattr(ssl_utils, "get_ssl_context", lambda: True)
        built: list[dict] = []
        context = ssl.create_default_context()

        def _create(**kwargs):
            built.append(kwargs)
            return context

        monkeypatch.setattr(httpx, "create_ssl_context", _create)
        clients: list[dict] = []
        real_init = httpx.AsyncClient.__init__

        def _init(self, **kwargs):
            clients.append(kwargs)
            real_init(self, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)
        self._stub_head(monkeypatch, headers={"x-amz-bucket-region": "eu-west-1"})
        assert await _REAL_LOOKUP_BUCKET_REGION("b") == "eu-west-1"
        assert built == [{"verify": True, "trust_env": True}]
        assert clients[0]["verify"] is context

    async def test_rebuild_uses_credentials_as_given(self, monkeypatch):
        from application_sdk import _obstore_config
        from application_sdk.storage import cloud

        built: list[tuple[str, dict]] = []

        def _make(settings, **_kwargs):
            config, _opts = _obstore_config.s3_store_args(settings, {})
            built.append((settings.bucket, dict(config or {})))
            return MemoryStore()

        monkeypatch.setattr(_obstore_config, "build_s3_store", _make)
        monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("AWS_ENDPOINT", raising=False)
        monkeypatch.setattr(cloud, "_lookup_bucket_region", _async_return("us-west-2"))
        credentials = {
            "authType": "s3",
            "username": "access-a",
            "password": "secret-a",
            "extra": {"s3_bucket": "b"},
        }
        store = CloudStore.from_credentials(credentials)
        credentials["username"] = "access-b"
        credentials["extra"]["s3_bucket"] = "other"
        await store.list("x")
        bucket, config = built[-1]
        assert bucket == "b"
        assert config["aws_access_key_id"] == "access-a"
        assert config["aws_region"] == "us-west-2"

    async def test_download_checks_arguments_before_lookup(self, monkeypatch):
        from application_sdk.storage import cloud

        self._regions_built(monkeypatch)
        lookup = MagicMock(side_effect=_async_return("us-west-2"))
        monkeypatch.setattr(cloud, "_lookup_bucket_region", lookup)
        store = CloudStore.from_credentials(
            {"authType": "s3", "extra": {"s3_bucket": "b"}}
        )
        with pytest.raises(StorageConfigError):
            await store.download(key="k", prefix="p")
        lookup.assert_not_called()


_GCS_VPC_SC_403 = (
    "Generic GCS error: Error performing list request: Error performing GET "
    "https://storage.googleapis.com/storage/v1/b/example-bucket/o: Client error "
    "with status 403 Forbidden: <?xml version='1.0'?><Error>"
    "<Code>SecurityPolicyViolated</Code>"
    "<Message>Request violates VPC Service Controls.</Message></Error>"
)
_S3_ACCESS_DENIED_403 = (
    "Generic S3 error: Error performing list request: non-2xx status code: 403 "
    "<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"
)


class TestListPermissionDenied:
    """A 401/403 listing a bucket is the caller's to fix, not a retryable outage."""

    @pytest.fixture(params=["_list_keys", "_list_keys_with_meta"])
    def list_fn(self, request):
        return request.param

    async def _list(self, monkeypatch, list_fn, message, provider="gcs"):
        async def _boom(*_a, **_k):
            raise RuntimeError(message)

        monkeypatch.setattr(_cloud_module, "_list_items", _boom)
        store = CloudStore(
            GCSStore("example-bucket", skip_signature=True), provider=provider
        )
        return await getattr(store, list_fn)("prefix/")

    async def test_gcs_vpc_sc_403_is_user_permission_error(self, monkeypatch, list_fn):
        with pytest.raises(StoragePermissionError) as ei:
            await self._list(monkeypatch, list_fn, _GCS_VPC_SC_403)
        err = ei.value
        assert err.effective_retryable is False
        assert err.audience.name == "USER"
        assert err.http_status == 403
        assert err.provider_code == "SecurityPolicyViolated"
        assert err.target == "gs://example-bucket/prefix/"
        assert "VPC Service Controls" in str(err)

    async def test_s3_access_denied_403_is_permission_error(self, monkeypatch, list_fn):
        with pytest.raises(StoragePermissionError) as ei:
            await self._list(monkeypatch, list_fn, _S3_ACCESS_DENIED_403, provider="s3")
        assert ei.value.provider_code == "AccessDenied"
        assert ei.value.http_status == 403

    async def test_503_stays_retryable_storage_error(self, monkeypatch, list_fn):
        with pytest.raises(StorageError) as ei:
            await self._list(
                monkeypatch, list_fn, "non-2xx status code: 503 Service Unavailable"
            )
        assert not isinstance(ei.value, StoragePermissionError)
        assert ei.value.effective_retryable is True

    async def test_typed_obstore_denial_without_status_text(self, monkeypatch, list_fn):
        async def _boom(*_a, **_k):
            raise UnauthenticatedError("credential rejected")

        monkeypatch.setattr(_cloud_module, "_list_items", _boom)
        store = CloudStore(
            GCSStore("example-bucket", skip_signature=True), provider="gcs"
        )
        with pytest.raises(StorageAuthError) as ei:
            await getattr(store, list_fn)("prefix/")
        assert ei.value.http_status == 401
        assert ei.value.provider_code is None


def _gcs_store() -> CloudStore:
    return CloudStore(GCSStore("example-bucket", skip_signature=True), provider="gcs")


def _wrapped_403(key: str) -> StorageError:
    """A 403 as the shared primitives deliver it: a retryable StorageError chained to the driver error."""
    try:
        raise RuntimeError(_GCS_VPC_SC_403)
    except RuntimeError as driver:
        err = StorageError(f"Failed on {key}", key=key, cause=driver)
        err.__cause__ = driver
        return err


class TestReadWritePermissionDenied:
    """Reads and writes map a 401/403 the same way listing does."""

    async def test_get_bytes_403(self, monkeypatch):
        async def _boom(*_a, **_k):
            raise PermissionDeniedError(_GCS_VPC_SC_403)

        monkeypatch.setattr(obstore, "get_async", _boom)
        with pytest.raises(StoragePermissionError) as ei:
            await _gcs_store().get_bytes("data/a.json")
        assert ei.value.target == "gs://example-bucket/data/a.json"
        assert ei.value.provider_code == "SecurityPolicyViolated"
        assert ei.value.effective_retryable is False

    async def test_get_bytes_outage_carries_the_shared_evidence(self, monkeypatch):
        """A failed read gets the primitives' evidence, not a bare StorageError."""

        async def _boom(*_a, **_k):
            raise RuntimeError(
                "Generic GCS error: Error performing GET "
                "https://storage.example.invalid/data/a.json in 3ms - Server "
                "returned non-2xx status code: 503 Service Unavailable: "
                "<Error><Code>ServiceUnavailable</Code></Error>"
            )

        monkeypatch.setattr(obstore, "get_async", _boom)
        with pytest.raises(StorageError) as ei:
            await _gcs_store().get_bytes("data/a.json")
        assert type(ei.value) is StorageError
        assert ei.value.http_status == 503
        assert ei.value.provider_code == "ServiceUnavailable"
        assert ei.value.target == "gs://example-bucket/data/a.json"
        assert ei.value.effective_retryable is True

    async def test_get_bytes_typed_not_found(self, monkeypatch):
        from obstore.exceptions import NotFoundError

        async def _boom(*_a, **_k):
            raise NotFoundError("Object at location data/a.json not found")

        monkeypatch.setattr(obstore, "get_async", _boom)
        with pytest.raises(StorageNotFoundError) as ei:
            await _gcs_store().get_bytes("data/a.json")
        assert ei.value.key == "data/a.json"
        assert ei.value.target == "gs://example-bucket/data/a.json"

    async def test_upload_bytes_403(self, monkeypatch):
        def _boom_open(*_a, **_k):
            raise RuntimeError(_S3_ACCESS_DENIED_403)

        monkeypatch.setattr(obstore, "open_writer_async", _boom_open)
        with pytest.raises(StoragePermissionError) as ei:
            await _gcs_store().upload_bytes("out/a.json", b"x")
        assert ei.value.provider_code == "AccessDenied"

    async def test_download_single_wrapped_403(self, monkeypatch, tmp_path):
        async def _boom(key, *_a, **_k):
            raise _wrapped_403(key)

        monkeypatch.setattr(_cloud_module, "download_file_chunked", _boom)
        with pytest.raises(StoragePermissionError) as ei:
            await _gcs_store().download(key="data/a.json", output_dir=tmp_path)
        assert ei.value.http_status == 403
        assert ei.value.key == "data/a.json"

    async def test_upload_wrapped_403(self, monkeypatch, tmp_path):
        src = tmp_path / "a.json"
        src.write_bytes(b"x")

        async def _boom(key, *_a, **_k):
            raise _wrapped_403(key)

        monkeypatch.setattr(_cloud_module, "upload_file", _boom)
        with pytest.raises(StoragePermissionError):
            await _gcs_store().upload(src, "out/a.json")

    async def test_wrapped_503_is_reraised_unchanged(self, monkeypatch, tmp_path):
        original = StorageError("Failed", key="data/a.json")

        async def _boom(*_a, **_k):
            raise original

        monkeypatch.setattr(_cloud_module, "download_file_chunked", _boom)
        with pytest.raises(StorageError) as ei:
            await _gcs_store().download(key="data/a.json", output_dir=tmp_path)
        assert ei.value is original


# An Azure service-principal secret the identity provider refused. obstore
# reports the failed token request as a GenericError, so only the status text
# says it was a 401.
_AZURE_TOKEN_401 = (
    "Generic MicrosoftAzure error: Error performing token request: Error "
    "performing POST https://login.microsoftonline.com/example-tenant/oauth2/v2.0/"
    "token in 77ms - Server returned non-2xx status code: 401 Unauthorized: "
    '{"error":"invalid_client","error_description":"AADSTS7000215: Invalid '
    'client secret provided.","error_codes":[7000215]}'
)
_GATEWAY_1005_401 = (
    "Generic S3 error: Error performing GET request: non-2xx status code: 401 "
    '{"code": 1005, "error": "Invalid Client"}'
)


def _wrapped(message: str, key: str) -> StorageError:
    """A driver error as the head path delivers it: a StorageError chained to it."""
    try:
        raise RuntimeError(message)
    except RuntimeError as driver:
        err = StorageError(f"Failed to head key '{key}'", key=key, cause=driver)
        err.__cause__ = driver
        return err


class TestAuthenticationRejected:
    """A 401 is the credential itself being rejected: AUTH, not PERMISSION."""

    async def test_download_single_azure_token_401(self, monkeypatch, tmp_path):
        async def _boom(key, *_a, **_k):
            raise _wrapped(_AZURE_TOKEN_401, key)

        monkeypatch.setattr(_cloud_module, "download_file_chunked", _boom)
        with pytest.raises(StorageAuthError) as ei:
            await _gcs_store().download(key="specs/api.json", output_dir=tmp_path)
        err = ei.value
        assert err.category.name == "AUTH"
        assert err.audience.name == "USER"
        assert err.effective_retryable is False
        assert err.http_status == 401
        assert err.key == "specs/api.json"
        assert "secret value rather than the secret ID" in str(err)

    def test_exported_from_storage_package(self):
        import application_sdk.storage as storage

        assert "StorageAuthError" in storage.__all__
        assert storage.StorageAuthError is StorageAuthError

    async def test_auth_error_is_still_a_permission_error(self, monkeypatch):
        """Existing ``except StoragePermissionError`` blocks keep catching a 401."""

        async def _boom(*_a, **_k):
            raise RuntimeError(_AZURE_TOKEN_401)

        monkeypatch.setattr(obstore, "get_async", _boom)
        with pytest.raises(StoragePermissionError):
            await _gcs_store().get_bytes("specs/api.json")

    async def test_403_stays_permission_not_auth(self, monkeypatch):
        async def _boom(*_a, **_k):
            raise PermissionDeniedError(_GCS_VPC_SC_403)

        monkeypatch.setattr(obstore, "get_async", _boom)
        with pytest.raises(StoragePermissionError) as ei:
            await _gcs_store().get_bytes("data/a.json")
        assert not isinstance(ei.value, StorageAuthError)
        assert ei.value.category.name == "PERMISSION"

    async def test_gateway_leaf_is_reraised_unchanged(self, monkeypatch, tmp_path):
        original = StorageGatewayAuthUnavailableError(
            "gateway lookup failed", key="data/a.json", http_status=401
        )

        async def _boom(*_a, **_k):
            raise original

        monkeypatch.setattr(_cloud_module, "download_file_chunked", _boom)
        with pytest.raises(StorageError) as ei:
            await _gcs_store().download(key="data/a.json", output_dir=tmp_path)
        assert ei.value is original

    async def test_raw_gateway_1005_is_not_a_credential_error(self, monkeypatch):
        async def _boom(*_a, **_k):
            raise RuntimeError(_GATEWAY_1005_401)

        monkeypatch.setattr(obstore, "get_async", _boom)
        with pytest.raises(StorageError) as ei:
            await _gcs_store().get_bytes("data/a.json")
        assert not isinstance(ei.value, StoragePermissionError)
        assert ei.value.effective_retryable is True


# ---------------------------------------------------------------------------
# First failure: no sibling transfer outlives the raise (FND-4277)
# ---------------------------------------------------------------------------


class TestFirstFailureStopsSiblings:
    async def test_download_prefix_failure_cancels_and_drains_siblings(self, tmp_path):
        store = CloudStore(MemoryStore(), provider="memory")
        for name in ("a", "bad", "c"):
            await store.upload_bytes(f"p/{name}.txt", b"x")
        probe = SiblingProbe(siblings=2)
        order = {"p/a.txt": 0, "p/c.txt": 1}

        async def _download(key, local_path, *args, **kwargs):
            if key == "p/bad.txt":
                await probe.fail(StorageError("bad object"))
            await probe.sibling(order[key])

        # CloudStore's prefix download runs on batch's engine.
        with (
            patch.object(_batch_module, "download_file_chunked", _download),
            pytest.raises(StorageError, match="bad object"),
        ):
            await store.download(prefix="p", output_dir=tmp_path / "out")

        await probe.assert_no_sibling_outlived_the_raise()

    async def test_upload_dir_failure_cancels_drains_and_stays_typed(self, tmp_path):
        store = CloudStore(MemoryStore(), provider="memory")
        src = tmp_path / "src"
        src.mkdir()
        for name in ("a", "bad", "c"):
            (src / f"{name}.txt").write_bytes(b"x")
        probe = SiblingProbe(siblings=2)
        order = {"a.txt": 0, "c.txt": 1}

        async def _upload(self, path, key):
            if key == "bad.txt":
                await probe.fail(ValueError("not a storage failure"))
            await probe.sibling(order[key])

        with (
            patch.object(CloudStore, "upload", _upload),
            pytest.raises(ValueError, match="not a storage failure") as exc_info,
        ):
            await store.upload_dir(src)

        # A lone failure keeps the bare shape asyncio.gather gave callers.
        assert not isinstance(exc_info.value, BaseExceptionGroup)
        await probe.assert_no_sibling_outlived_the_raise()


# ---------------------------------------------------------------------------
# CloudStore runs on the shared primitives and engines (FND-4684)
# ---------------------------------------------------------------------------


class TestCloudStoreDelegatesToBatch:
    async def test_upload_dir_ships_local_sha256_files_and_writes_no_sidecars(
        self, tmp_path
    ):
        """A customer's ``.sha256`` file is data, and no SDK sidecar is added."""
        mem = MemoryStore()
        store = CloudStore(mem, provider="memory")
        src = tmp_path / "src"
        (src / "sub").mkdir(parents=True)
        (src / "a.json").write_bytes(b"{}")
        (src / "sub" / "release.tar.gz.sha256").write_bytes(b"abc")

        keys = await store.upload_dir(src, "out")

        assert sorted(keys) == ["out/a.json", "out/sub/release.tar.gz.sha256"]
        assert await store.list("out") == sorted(keys)

    async def test_prefix_download_keeps_sha256_keys(self, tmp_path):
        store = CloudStore(MemoryStore(), provider="memory")
        await store.upload_bytes("p/data.bin", b"d")
        await store.upload_bytes("p/data.bin.sha256", b"customer digest")

        paths = await store.download(prefix="p", output_dir=tmp_path)

        assert sorted(p.name for p in paths) == ["data.bin", "data.bin.sha256"]
        assert (tmp_path / "data.bin.sha256").read_bytes() == b"customer digest"

    async def test_prefix_download_403_names_the_failing_key(
        self, monkeypatch, tmp_path
    ):
        from application_sdk.storage import batch as batch_module

        store = CloudStore(MemoryStore(), provider="memory")
        await store.upload_bytes("p/a.json", b"{}")

        async def _denied(key, *_a, **_k):
            raise StorageError(
                "denied", key=key, cause=PermissionDeniedError(_GCS_VPC_SC_403)
            )

        monkeypatch.setattr(batch_module, "download_file_chunked", _denied)
        with pytest.raises(StoragePermissionError) as ei:
            await store.download(prefix="p", output_dir=tmp_path)
        assert ei.value.key == "p/a.json"

    async def test_upload_bytes_readback_catches_a_dropped_object(self):

        class _Discarding:
            def __init__(self, *_a, **_k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_e):
                return None

            async def write(self, buffer):
                return len(buffer)

        store = CloudStore(MemoryStore(), provider="memory")
        with (
            patch("obstore.open_writer_async", _Discarding),
            pytest.raises(StorageError, match="absent from the store"),
        ):
            await store.upload_bytes("out/x.bin", b"data")

    async def test_upload_bytes_reads_back_by_default(self):
        """Same protection as upload: one HEAD confirms the write landed."""
        from unittest.mock import AsyncMock

        store = CloudStore(MemoryStore(), provider="memory")
        with patch(
            "obstore.head_async",
            AsyncMock(return_value={"size": 4, "e_tag": None}),
        ) as head:
            await store.upload_bytes("out/x.bin", b"data")
        head.assert_awaited_once()

    async def test_upload_bytes_verify_false_sends_only_the_write(self):
        """A PUT-only bucket policy can opt out per call."""
        from unittest.mock import AsyncMock

        store = CloudStore(MemoryStore(), provider="memory")
        with (
            patch(
                "obstore.head_async",
                AsyncMock(side_effect=AssertionError("HEAD sent")),
            ) as head,
            patch("obstore.list", side_effect=AssertionError("LIST sent")),
        ):
            assert await store.upload_bytes("out/x.bin", b"data", verify=False) == 4
        head.assert_not_called()
        assert await store.get_bytes("out/x.bin") == b"data"

    async def test_upload_dir_file_vanishing_after_walk_is_a_keyed_storage_error(
        self, tmp_path
    ):
        """A source file gone before its upload surfaces typed, not as OSError."""
        from application_sdk.storage import batch as batch_module

        store = CloudStore(MemoryStore(), provider="memory")
        src = tmp_path / "src"
        src.mkdir()
        (src / "gone.txt").write_bytes(b"x")
        real_walk = os.walk

        def _walk_then_delete(*args, **kwargs):
            entries = list(real_walk(*args, **kwargs))
            (src / "gone.txt").unlink()
            return iter(entries)

        with (
            private_stdlib(batch_module, "os") as local_os,
            patch.object(local_os, "walk", _walk_then_delete),
            pytest.raises(StorageError) as ei,
        ):
            await store.upload_dir(src, "out")
        assert "gone.txt" in str(ei.value)
        assert isinstance(ei.value.__cause__, FileNotFoundError)

    async def test_mixed_prefix_download_failure_still_types_the_403(
        self, monkeypatch, tmp_path
    ):
        """A 403 grouped with a non-storage failure is still a USER error."""
        from application_sdk.storage import batch as batch_module

        store = CloudStore(MemoryStore(), provider="memory")
        await store.upload_bytes("p/a.json", b"{}")
        await store.upload_bytes("p/b.json", b"{}")
        both_started = asyncio.Event()
        started: list[str] = []

        async def _fail(key, *_a, **_k):
            started.append(key)
            if len(started) == 2:
                both_started.set()
            await both_started.wait()
            if key == "p/a.json":
                raise StorageError(
                    "denied", key=key, cause=PermissionDeniedError(_GCS_VPC_SC_403)
                )
            raise RuntimeError("local failure")

        monkeypatch.setattr(batch_module, "download_file_chunked", _fail)
        with pytest.raises(BaseExceptionGroup) as ei:
            await store.download(prefix="p", output_dir=tmp_path, max_concurrency=2)
        denied, rest = ei.value.split(StoragePermissionError)
        assert denied is not None and rest is not None
        (leaf,) = denied.exceptions
        assert leaf.key == "p/a.json"
        assert leaf.audience.name == "USER"
