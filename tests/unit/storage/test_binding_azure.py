"""Unit tests for Azure Blob bindings in create_store_from_binding.

Covers account key, SAS token, service principal, workload identity, managed
identity, environment, endpoint/emulator, certificate and MSI credential
shapes.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_sdk.storage.binding import (
    _AZURE_AUTHORITY_HOSTS,
    create_store_from_binding,
)
from application_sdk.storage.errors import (
    StorageConfigError,
)
from tests.unit.storage._binding_support import (
    _isolate_aws_region_env,  # noqa: F401
    _write_component,
)

# ---------------------------------------------------------------------------
# Azure / ADLS tests
# ---------------------------------------------------------------------------


class TestAzureAccountKey:
    @patch("obstore.store.AzureStore")
    def test_account_key_auth(self, mock_az_cls: MagicMock, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "myaccount",
                "containerName": "mycontainer",
                "accountKey": "KEY==",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        kw = mock_az_cls.call_args.kwargs
        assert kw["container_name"] == "mycontainer"
        assert kw["config"]["azure_storage_account_name"] == "myaccount"
        assert kw["config"]["azure_storage_account_key"] == "KEY=="
        assert "azure_storage_tenant_id" not in kw["config"]


class TestAzureSASToken:
    @patch("obstore.store.AzureStore")
    def test_sas_token_key(self, mock_az_cls: MagicMock, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "sasToken": "sv=2023&sig=abc",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_sas_key"] == "sv=2023&sig=abc"
        assert "azure_storage_account_key" not in config

    @patch("obstore.store.AzureStore")
    def test_sas_key_alias(self, mock_az_cls: MagicMock, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "sasKey": "sv=2023&sig=xyz",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_sas_key"] == "sv=2023&sig=xyz"


class TestAzureServicePrincipal:
    @patch("obstore.store.AzureStore")
    def test_sp_client_secret(self, mock_az_cls: MagicMock, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureTenantId": "tenant-123",
                "azureClientId": "client-456",
                "azureClientSecret": "secret-789",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_tenant_id"] == "tenant-123"
        assert config["azure_storage_client_id"] == "client-456"
        assert config["azure_storage_client_secret"] == "secret-789"
        assert "azure_storage_account_key" not in config

    @patch("obstore.store.AzureStore")
    def test_sp_with_unprefixed_aliases(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        """tenantId / clientId (no azure prefix) should work identically."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "tenantId": "tenant-123",
                "clientId": "client-456",
                "azureClientSecret": "secret-789",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_tenant_id"] == "tenant-123"
        assert config["azure_storage_client_id"] == "client-456"
        assert config["azure_storage_client_secret"] == "secret-789"


class TestAzureWorkloadIdentity:
    @patch("obstore.store.AzureStore")
    def test_tenant_and_client_only_is_workload_identity(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        """tenantId + clientId without a secret → AKS WI path."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureTenantId": "tid",
                "azureClientId": "cid",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_tenant_id"] == "tid"
        assert config["azure_storage_client_id"] == "cid"
        assert "azure_storage_client_secret" not in config
        assert "azure_storage_account_key" not in config

    @patch("obstore.store.AzureStore")
    def test_federated_token_file_in_metadata(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureTenantId": "tid",
                "azureClientId": "cid",
                "azureFederatedTokenFile": "/var/run/secrets/token",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_federated_token_file"] == "/var/run/secrets/token"


class TestAzureManagedIdentity:
    @patch("obstore.store.AzureStore")
    def test_client_id_only_is_user_assigned_mi(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {"accountName": "acct", "containerName": "ctr", "azureClientId": "cid"},
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_client_id"] == "cid"
        assert "azure_storage_tenant_id" not in config
        assert "azure_storage_client_secret" not in config

    @patch("obstore.store.AzureStore")
    def test_no_creds_passes_config_none(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        """accountName + containerName only → empty az_config → config=None (DefaultAzureCredential)."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {"accountName": "", "containerName": "ctr"},
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config is None or not config


class TestAzureEnvironment:
    @pytest.mark.parametrize(
        "env_name,expected_host",
        list(_AZURE_AUTHORITY_HOSTS.items()),
    )
    @patch("obstore.store.AzureStore")
    def test_known_environment_values(
        self, mock_az_cls: MagicMock, env_name: str, expected_host: str, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path / env_name,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureEnvironment": env_name,
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_authority_host"] == expected_host

    def test_unknown_environment_raises(self, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureEnvironment": "AzureMars",
            },
        )
        with pytest.raises(StorageConfigError, match="Unknown azureEnvironment"):
            create_store_from_binding("objectstore", components_dir=components_dir)


class TestAzureEndpointAndEmulator:
    @patch("obstore.store.AzureStore")
    def test_custom_endpoint_translated(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "devstoreaccount1",
                "containerName": "ctr",
                "accountKey": "KEY==",
                "endpoint": "http://127.0.0.1:10000",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_endpoint"] == "http://127.0.0.1:10000"

    @patch("obstore.store.AzureStore")
    def test_http_endpoint_infers_allow_http(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "devstoreaccount1",
                "containerName": "ctr",
                "accountKey": "KEY==",
                "endpoint": "http://127.0.0.1:10000",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_az_cls.call_args.kwargs["client_options"]
        assert client_options["allow_http"] is True

    @pytest.mark.parametrize(
        "endpoint", ["HTTP://127.0.0.1:10000", "Http://127.0.0.1:10000"]
    )
    @patch("obstore.store.AzureStore")
    def test_http_endpoint_infers_allow_http_case_insensitive(
        self, mock_az_cls: MagicMock, tmp_path: Path, endpoint: str
    ) -> None:
        components_dir = _write_component(
            tmp_path / endpoint[:4],
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "devstoreaccount1",
                "containerName": "ctr",
                "accountKey": "KEY==",
                "endpoint": endpoint,
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_az_cls.call_args.kwargs["client_options"]
        assert client_options["allow_http"] is True

    @patch("obstore.store.AzureStore")
    def test_https_endpoint_does_not_set_allow_http(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "accountKey": "KEY==",
                "endpoint": "https://acct.blob.core.windows.net",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        client_options = mock_az_cls.call_args.kwargs["client_options"]
        assert "allow_http" not in client_options

    @patch("obstore.store.AzureStore")
    def test_use_emulator_flag(self, mock_az_cls: MagicMock, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "devstoreaccount1",
                "containerName": "ctr",
                "useEmulator": "true",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert config["azure_storage_use_emulator"] == "true"


class TestAzureCertificateProvider:
    @patch(
        "application_sdk.storage._worker_credential_providers.AzureCredentialProvider"
    )
    @patch("application_sdk.storage._worker_credential_providers.CertificateCredential")
    @patch("obstore.store.AzureStore")
    def test_cert_file_creates_provider(
        self,
        mock_az_cls: MagicMock,
        mock_cert_cred: MagicMock,
        mock_az_prov: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_az_cls.return_value = MagicMock()
        mock_cert_cred.return_value = MagicMock()
        mock_az_prov.return_value = MagicMock()

        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureTenantId": "tid",
                "azureClientId": "cid",
                "azureCertificateFile": "/certs/app.pfx",
                "azureCertificatePassword": "certpass",
            },
        )
        create_store_from_binding("objectstore", components_dir=components_dir)

        mock_cert_cred.assert_called_once()
        cert_kwargs = mock_cert_cred.call_args.kwargs
        assert cert_kwargs["tenant_id"] == "tid"
        assert cert_kwargs["client_id"] == "cid"
        assert cert_kwargs["certificate_path"] == "/certs/app.pfx"
        assert cert_kwargs["password"] == "certpass"
        mock_az_prov.assert_called_once()
        kw = mock_az_cls.call_args.kwargs
        assert kw["credential_provider"] is not None
        assert "azure_storage_account_key" not in (kw.get("config") or {})

    def test_cert_without_tenant_and_client_id_raises(self, tmp_path: Path) -> None:
        """azureCertificateFile without azureTenantId/azureClientId → StorageConfigError."""
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureCertificateFile": "/certs/app.pfx",
                # tenant and client IDs intentionally omitted
            },
        )
        with pytest.raises(StorageConfigError, match="azureTenantId and azureClientId"):
            create_store_from_binding("objectstore", components_dir=components_dir)

    @patch("obstore.store.AzureStore")
    def test_multiple_auth_modes_logs_warning(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        """accountKey + service-principal fields both set → warning logged."""
        mock_az_cls.return_value = MagicMock()
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "accountKey": "key123",
                "azureTenantId": "tid",
                "azureClientId": "cid",
                "azureClientSecret": "secret",
            },
        )
        with patch("application_sdk.storage.binding._get_logger") as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        mock_logger.warning.assert_called_once()
        assert "multiple auth modes" in mock_logger.warning.call_args.args[0]

        # accountKey takes priority — key must appear in config
        config = mock_az_cls.call_args.kwargs.get("config") or {}
        assert config.get("azure_storage_account_key") == "key123"

    @patch(
        "application_sdk.storage._worker_credential_providers.AzureCredentialProvider"
    )
    @patch("application_sdk.storage._worker_credential_providers.CertificateCredential")
    @patch("obstore.store.AzureStore")
    def test_cert_only_does_not_trigger_multiple_modes_warning(
        self,
        mock_az_cls: MagicMock,
        mock_cert_cred: MagicMock,
        mock_az_prov: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Cert auth (tenant+client+cert, no secret) must not fire the multi-mode warning.

        Previously the WI classifier matched cert auth because it checks
        tenant_id + client_id + not client_secret, which is also true for cert.
        """
        mock_az_cls.return_value = MagicMock()
        mock_cert_cred.return_value = MagicMock()
        mock_az_prov.return_value = MagicMock()

        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "azureTenantId": "tid",
                "azureClientId": "cid",
                "azureCertificateFile": "/certs/app.pfx",
            },
        )
        with patch("application_sdk.storage.binding._get_logger") as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger
            create_store_from_binding("objectstore", components_dir=components_dir)

        mock_logger.warning.assert_not_called()


class TestAzureMsiExtras:
    @patch("obstore.store.AzureStore")
    def test_msi_endpoint_and_resource_id(
        self, mock_az_cls: MagicMock, tmp_path: Path
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {
                "accountName": "acct",
                "containerName": "ctr",
                "msiEndpoint": "http://169.254.169.254/metadata/identity/oauth2/token",
                "msiResourceId": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/myid",
            },
        )
        mock_az_cls.return_value = MagicMock()
        create_store_from_binding("objectstore", components_dir=components_dir)

        config = mock_az_cls.call_args.kwargs["config"]
        assert "azure_storage_msi_endpoint" in config
        assert "azure_storage_msi_resource_id" in config


class TestAzurePlainHttpWarning:
    """An Azure binding on plain HTTP warns once, naming the binding only."""

    @pytest.mark.parametrize(
        ("extra", "reason"),
        [
            ({"endpoint": "http://127.0.0.1:10000"}, "http:// endpoint"),
            ({"useEmulator": "true"}, "useEmulator=true"),
        ],
    )
    @patch("obstore.store.AzureStore")
    def test_warns_once_per_binding(
        self,
        mock_az_cls: MagicMock,
        tmp_path: Path,
        extra: dict[str, str],
        reason: str,
    ) -> None:
        components_dir = _write_component(
            tmp_path,
            "objectstore",
            "bindings.azure.blobstorage",
            {"accountName": "acct", "containerName": "ctr", **extra},
        )
        mock_az_cls.return_value = MagicMock()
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
        assert mock_az_cls.call_args.kwargs["client_options"]["allow_http"] is True
