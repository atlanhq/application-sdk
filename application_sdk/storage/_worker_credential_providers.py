"""obstore credential-provider factories only the worker uses: Azure certificate
auth and Google Application Default Credentials.

``azure-identity`` and ``google-auth`` are core SDK dependencies, so these
factories are always available regardless of which extras a connector installs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from azure.identity import CertificateCredential
from obstore.auth.azure import AzureCredentialProvider

if TYPE_CHECKING:
    from obstore.auth.google import GoogleCredentialProvider


def make_azure_certificate_provider(
    *,
    tenant_id: str,
    client_id: str,
    certificate_path: str | None = None,
    certificate_data: bytes | None = None,
    certificate_password: str | None = None,
    authority_host: str | None = None,
) -> AzureCredentialProvider:
    """Return an obstore AzureCredentialProvider backed by a certificate credential.

    Wraps ``azure.identity.CertificateCredential`` in
    ``obstore.auth.azure.AzureCredentialProvider``.

    Supply exactly one of *certificate_path* (path to a PFX/PEM file) or
    *certificate_data* (PEM bytes — see ``azureCertificate`` in the Dapr component
    YAML; for binary PFX use ``azureCertificateFile`` instead).
    """
    cred_kwargs: dict[str, Any] = {
        "tenant_id": tenant_id,
        "client_id": client_id,
    }
    if certificate_path:
        cred_kwargs["certificate_path"] = certificate_path
    if certificate_data:
        cred_kwargs["certificate_data"] = certificate_data
    if certificate_password:
        cred_kwargs["password"] = certificate_password
    if authority_host:
        cred_kwargs["authority"] = authority_host

    credential = CertificateCredential(**cred_kwargs)
    return AzureCredentialProvider(credential=credential)


def make_gcs_adc_provider() -> GoogleCredentialProvider:
    """Return an obstore GCS credential provider backed by google-auth (ADC).

    Wraps ``obstore.auth.google.GoogleCredentialProvider``, which resolves
    Application Default Credentials via ``google.auth.default()`` and mints a
    short-lived OAuth token. This is the GCS ADC / Workload-Identity path —
    notably it handles Workload Identity Federation ``external_account`` files
    (e.g. GitHub OIDC → GCP, GKE WI), which obstore's built-in GCS
    credential-file decoder cannot. Imported lazily so google-auth is only
    needed when the GCS ADC path is actually exercised.

    Credentials are scoped to ``cloud-platform``: ``google.auth.default()`` yields
    unscoped credentials, but the WIF ``external_account`` → service-account
    impersonation ``generateAccessToken`` call requires a non-empty scope (an
    unscoped request fails with HTTP 400 INVALID_ARGUMENT).
    """
    import google.auth  # noqa: PLC0415
    from obstore.auth.google import GoogleCredentialProvider  # noqa: PLC0415

    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    return GoogleCredentialProvider(credentials=credentials)
