"""
Azure authentication provider for the application-sdk framework.

This module provides the AzureAuthProvider class that handles Azure
Service Principal authentication for the application-sdk framework.

Example:
    >>> from application_sdk.clients.azure.auth import AzureAuthProvider
    >>> import asyncio
    >>>
    >>> # Create authentication provider
    >>> auth_provider = AzureAuthProvider()
    >>>
    >>> # Authenticate with Service Principal credentials
    >>> credentials = {
    ...     "tenant_id": "your-tenant-id",
    ...     "client_id": "your-client-id",
    ...     "client_secret": "your-client-secret"
    ... }
    >>>
    >>> # Create credential
    >>> credential = await auth_provider.create_credential(
    ...     auth_type="service_principal",
    ...     credentials=credentials
    ... )
    >>>
    >>> # Alternative credential key formats are also supported
    >>> alt_credentials = {
    ...     "tenantId": "your-tenant-id",      # camelCase
    ...     "clientId": "your-client-id",      # camelCase
    ...     "clientSecret": "your-client-secret"  # camelCase
    ... }
    >>>
    >>> credential = await auth_provider.create_credential(
    ...     auth_type="service_principal",
    ...     credentials=alt_credentials
    ... )
    >>>
    >>> # Error handling for missing credentials
    >>> try:
    ...     await auth_provider.create_credential(
    ...         auth_type="service_principal",
    ...         credentials={"tenant_id": "only-tenant"}  # Missing client_id and client_secret
    ...     )
    ... except AzureCredentialParseError as e:
    ...     print(f"Authentication failed: {e}")
    ...     # Output: Authentication failed: [AAF-CRD-003] Invalid credential parameters | ...
    >>>
    >>> # Unsupported authentication type
    >>> try:
    ...     await auth_provider.create_credential(
    ...         auth_type="unsupported_type",
    ...         credentials=credentials
    ...     )
    ... except AzureCredentialParseError as e:
    ...     print(f"Authentication failed: {e}")
    ...     # Output: Authentication failed: [AAF-CRD-003] Only 'service_principal' authentication is supported
"""

from typing import Any

from azure.core.credentials import TokenCredential
from azure.core.exceptions import ClientAuthenticationError
from azure.identity import ClientSecretCredential
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from application_sdk._runtime.offload import run_in_thread
from application_sdk.clients.azure import AZURE_MANAGEMENT_API_ENDPOINT
from application_sdk.clients.azure.azure_errors import (
    _AZURE_TRANSPORT_ERRORS,
    AzureCredentialError,
    AzureCredentialParseError,
    AzureCredentialTypeError,
    _transport_failure,
    _unreachable,
)
from application_sdk.errors import AppError
from application_sdk.observability.logger_adaptor import get_logger

__all__ = [
    "AzureAuthProvider",
    "ServicePrincipalCredentials",
]


logger = get_logger(__name__)


class ServicePrincipalCredentials(BaseModel):
    """
    Pydantic model for Azure Service Principal credentials.

    Supports both snake_case and camelCase field names through field aliases.
    All fields are required for service principal authentication.

    Attributes:
        tenant_id: Azure tenant ID (also accepts 'tenantId').
        client_id: Azure client ID (also accepts 'clientId').
        client_secret: Azure client secret (also accepts 'clientSecret').
    """

    tenant_id: str = Field(
        ...,
        alias="tenantId",
        description="Azure tenant ID for service principal authentication",
    )
    client_id: str = Field(
        ...,
        alias="clientId",
        description="Azure client ID for service principal authentication",
    )
    client_secret: str = Field(
        ...,
        alias="clientSecret",
        description="Azure client secret for service principal authentication",
    )

    model_config = ConfigDict(
        populate_by_name=True,  # Allow both field name and alias
        extra="ignore",  # Ignore additional fields (Azure client may need extra fields like storage_account_name, network_config, etc.)
        validate_assignment=True,  # Validate on assignment
    )


class AzureAuthProvider:
    """
    Azure authentication provider for handling Service Principal authentication.

    This class provides a unified interface for creating Azure credentials
    using Service Principal authentication with Azure SDK.

    Supported authentication method:
    - service_principal: Using client ID, client secret, and tenant ID
    """

    def __init__(self):
        """Initialize the Azure authentication provider."""

    async def create_credential(
        self,
        auth_type: str = "service_principal",
        credentials: dict[str, Any] | None = None,
    ) -> TokenCredential:
        """
        Create Azure credential using Service Principal authentication.

        Args:
            auth_type (str): Type of authentication to use.
                Currently only supports 'service_principal'.
            credentials (Optional[Dict[str, Any]]): Service Principal credentials.
                Required fields: tenant_id, client_id, client_secret.

        Returns:
            TokenCredential: Azure credential instance.

        Raises:
            AzureCredentialParseError: If authentication type is not supported or credentials are invalid.
            AzureCredentialError: If Azure credential creation fails.
        """
        try:
            logger.debug("Creating Azure credential: %s", auth_type)

            if auth_type.lower() != "service_principal":
                raise AzureCredentialParseError(
                    message="Only 'service_principal' authentication is supported",
                    received_auth_type=auth_type,
                )

            if not credentials:
                raise AzureCredentialParseError(
                    message="Credentials required for service principal authentication",
                )

            return await self._create_service_principal_credential(credentials)

        except ClientAuthenticationError as e:
            raise AzureCredentialError(cause=e) from e
        except ValueError as e:
            raise AzureCredentialParseError(
                message="Invalid credential parameters", cause=e
            ) from e
        except TypeError as e:
            raise AzureCredentialTypeError(cause=e) from e
        except AppError:
            raise
        # conformance: ignore[E004] exception re-raised as typed AzureCredentialParseError with cause preserved; no swallow
        except Exception as e:
            raise AzureCredentialParseError(message="Unexpected error", cause=e) from e

    async def _create_service_principal_credential(
        self, credentials: dict[str, Any]
    ) -> ClientSecretCredential:
        """
        Create service principal credential.

        Args:
            credentials (Dict[str, Any]): Service principal credentials.
                Must include tenant_id, client_id, and client_secret.

        Returns:
            ClientSecretCredential: Service principal credential.

        Raises:
            AzureCredentialParseError: If required credentials are missing or invalid.
        """
        if not credentials:
            raise AzureCredentialParseError(
                message="Credentials required for service principal authentication",
            )

        try:
            # Validate credentials using Pydantic model
            validated_credentials = ServicePrincipalCredentials(**credentials)
        except ValidationError as e:
            # Pydantic provides detailed error messages for all validation errors
            # Format errors into a user-friendly message
            error_details = "; ".join(
                [
                    f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}"
                    for err in e.errors()
                ]
            )
            raise AzureCredentialParseError(
                message="Invalid credential parameters",
                validation_errors=error_details,
                cause=e,
            ) from e

        logger.debug(
            "Creating service principal credential: tenant_id=%s",
            validated_credentials.tenant_id,
        )

        try:
            return await run_in_thread(
                ClientSecretCredential,
                validated_credentials.tenant_id,
                validated_credentials.client_id,
                validated_credentials.client_secret,
            )
        except ValueError as e:
            raise AzureCredentialParseError(
                message="Invalid credential parameters", cause=e
            ) from e
        except TypeError as e:
            raise AzureCredentialTypeError(cause=e) from e
        except ClientAuthenticationError as e:
            raise AzureCredentialError(cause=e) from e
        except AppError:
            raise
        # conformance: ignore[E004] exception re-raised as typed AzureCredentialParseError with cause preserved; no swallow
        except Exception as e:
            raise AzureCredentialParseError(message="Unexpected error", cause=e) from e

    async def validate_credential(self, credential: TokenCredential) -> bool:
        """
        Validate Azure credential by attempting to get a token.

        Args:
            credential (TokenCredential): Azure credential to validate.

        Returns:
            bool: True if credential is valid, False otherwise.

        Raises:
            AzureClientUnreachableError: If Azure could not be reached (DNS
                failure, connection refused or reset, timeout). That says
                nothing about the credential, so it is not reported as False;
                the error is retryable.
        """
        try:
            logger.debug("Validating Azure credential")

            # Try to get a token for Azure Management API
            token = await run_in_thread(
                credential.get_token, AZURE_MANAGEMENT_API_ENDPOINT
            )

            if token and hasattr(token, "token"):
                logger.debug("Azure credential validation successful")
                return True
            else:
                logger.warning("Azure credential validation failed: No token received")
                return False

        except ClientAuthenticationError as e:
            transport = _transport_failure(e)
            if transport is not None:
                raise _unreachable(transport) from transport
            logger.warning(
                "Azure credential validation failed - authentication error",
                exc_info=True,
            )
            return False
        except _AZURE_TRANSPORT_ERRORS as e:
            raise _unreachable(e) from e
        except ValueError:
            logger.warning(
                "Azure credential validation failed - invalid parameters", exc_info=True
            )
            return False
        except Exception:
            logger.warning(
                "Azure credential validation failed - unexpected error", exc_info=True
            )
            return False
