"""Git-specific credential types."""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, model_validator
from typing_extensions import Self

from application_sdk.credentials.types import (
    BearerTokenCredential,
    CertificateCredential,
)

__all__ = [
    "GitSshCredential",
    "GitTokenCredential",
]


class GitSshCredential(CertificateCredential, frozen=True):
    """SSH key credential for Git operations.

    Inherits ``key_data`` (SSH private key) and ``passphrase`` from
    ``CertificateCredential``. The ``cert_data`` and ``ca_data`` fields
    are unused but present for protocol compatibility.
    """

    model_config = ConfigDict(frozen=True)

    # Same name as CertificateCredential's validator, so it replaces it:
    # an SSH credential needs the private key, a certificate alone is not one.
    @model_validator(mode="after")
    def _check_material(self) -> Self:
        if not self.key_data:
            raise ValueError(
                "GitSshCredential.key_data (SSH private key) must not be empty"
            )
        return self

    @property
    def credential_type(self) -> str:
        return "git_ssh"


class GitTokenCredential(BearerTokenCredential, frozen=True):
    """HTTPS PAT / deploy-token credential for Git operations.

    Inherits ``token`` from ``BearerTokenCredential``.
    """

    model_config = ConfigDict(frozen=True)

    @property
    def credential_type(self) -> str:
        return "git_token"


# ---------------------------------------------------------------------------
# Parser functions
# ---------------------------------------------------------------------------


def _parse_git_ssh(data: dict[str, Any]) -> GitSshCredential:
    return GitSshCredential.model_validate(data)


def _parse_git_token(data: dict[str, Any]) -> GitTokenCredential:
    return GitTokenCredential.model_validate(data)
