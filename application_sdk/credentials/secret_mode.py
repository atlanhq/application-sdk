"""The secret mode an SDR deployment declares (``ATLAN_SDR_SECRET_MODE``).

A Self-Deployed Runtime gets the values of a workflow's credential fields
from one of three places, and the deployment says which:

* ``enterprise`` -- the customer's secret manager (AWS Secrets Manager,
  HashiCorp Vault, Azure Key Vault, GCP Secret Manager through Dapr). The
  workflow config names secrets; a sensitive field must be resolved from
  the store and is refused when it carries a typed-in value.
* ``atlan_vault`` -- Atlan holds the values and delivers them sealed for this
  worker (:mod:`application_sdk.credentials.envelope`). The worker never reads
  a customer secret store for credentials, and refuses a workflow config that
  names one, or one whose sensitive values arrived unsealed.
* ``local`` -- a store on the runtime's own host (Dapr
  ``secretstores.local.env`` / ``secretstores.local.file``). Resolved and
  enforced as ``enterprise``; only the label differs.

The orchestrator stamps the mode on every app container it deploys
(``secret_mode`` in its config.yaml). Unset means *undeclared*: the worker
resolves credentials exactly as before the setting existed (literals fall
through, nothing is refused), so existing deployments keep working. Atlan
labels an undeclared deployment from the ``secretstore_binding_type`` its
worker reports on ``worker_start``.

The worker reports the declared mode on ``worker_start`` and every
``token_refresh`` (``secret_mode``), so Atlan can label the deployment.
"""

from __future__ import annotations

import enum
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from application_sdk.credentials.errors import CredentialRoutingError
from application_sdk.observability.logger_adaptor import get_logger

__all__ = [
    "SECRET_MODE_ENV",
    "SecretMode",
    "SecretModeViolationError",
    "current_secret_mode",
    "enforce_secret_mode",
    "is_sensitive_field",
    "parse_secret_mode",
    "reported_secret_mode",
    "sensitive_literal_fields",
    "store_sourced_fields",
]

logger = get_logger(__name__)

#: The env var the orchestrator sets on every app container it deploys.
SECRET_MODE_ENV = "ATLAN_SDR_SECRET_MODE"


class SecretMode(str, enum.Enum):
    """Where an SDR deployment's credential values come from."""

    ENTERPRISE = "enterprise"
    ATLAN_VAULT = "atlan_vault"
    LOCAL = "local"

    @property
    def label(self) -> str:
        """The customer-facing name of the mode."""
        return _LABELS[self]

    @property
    def reads_customer_store(self) -> bool:
        """Whether credentials resolve from a secret store on the runtime."""
        return self is not SecretMode.ATLAN_VAULT


_LABELS: dict[SecretMode, str] = {
    SecretMode.ENTERPRISE: "Enterprise secret manager",
    SecretMode.ATLAN_VAULT: "Atlan Vault",
    SecretMode.LOCAL: "Local secret store",
}

#: Values already warned about, so an invalid setting logs once per process.
_WARNED: set[str] = set()


def parse_secret_mode(value: str | None) -> SecretMode | None:
    """The mode *value* names, or ``None`` for empty or unknown.

    Case-insensitive; ``atlan-vault`` is accepted for ``atlan_vault``.
    """
    normalized = (value or "").strip().lower().replace("-", "_")
    if not normalized:
        return None
    try:
        return SecretMode(normalized)
    except ValueError:
        return None


def current_secret_mode() -> SecretMode | None:
    """The deployment's declared secret mode, read from the environment.

    Read at call time, not import time, so a test (or a worker that reloads
    its environment) sees the live value. An unknown value is logged once and
    treated as undeclared: a typo must not stop a running deployment, and the
    orchestrator validates the value before it sets it.
    """
    raw = os.getenv("ATLAN_SDR_SECRET_MODE", "")
    mode = parse_secret_mode(raw)
    if mode is None and raw.strip() and raw not in _WARNED:
        _WARNED.add(raw)
        logger.error(
            "Ignoring unknown %s value; expected one of %s. Credentials "
            "resolve as for an undeclared deployment.",
            SECRET_MODE_ENV,
            ", ".join(m.value for m in SecretMode),
        )
    return mode


def reported_secret_mode() -> str:
    """The value the worker reports on ``worker_start`` / ``token_refresh``.

    The declared mode, or ``""`` when undeclared (or unknown).
    """
    mode = current_secret_mode()
    return mode.value if mode is not None else ""


# ---------------------------------------------------------------------------
# Sensitive fields
# ---------------------------------------------------------------------------

#: Leaf field names treated as sensitive. A stopgap: the authoritative list is
#: each app's contract (``FieldSpec.sensitive`` / ``fieldType = "password"``,
#: rendered as ``ui.widget: password`` in the generated credential form). Until
#: the worker reads it from there, these names cover the fields the connector
#: contracts mark sensitive today.
_SENSITIVE_LEAVES: frozenset[str] = frozenset(
    {
        "password",
        "passphrase",
        "secret",
        "client_secret",
        "clientsecret",
        "secret_key",
        "secretkey",
        "secret_access_key",
        "private_key",
        "privatekey",
        "private_key_password",
        "private_key_passphrase",
        "api_key",
        "apikey",
        "api_token",
        "access_token",
        "refresh_token",
        "personal_access_token",
        "token",
        "service_account_json",
        "credentials_json",
    }
)

#: A value that names a file the worker fetches (``resolve_credential_file``),
#: not a typed-in secret.
_FILE_REF_PREFIX = "objectstore://"


def is_sensitive_field(path: str) -> bool:
    """Whether the credential field at dotted *path* holds a secret.

    Matched on the last path segment, so ``password``, ``basic.password``
    and ``extra.private_key`` are all sensitive.
    """
    leaf = path.rsplit(".", 1)[-1].strip().lower().replace("-", "_")
    return leaf in _SENSITIVE_LEAVES


def _flat_fields(raw: Mapping[str, Any]) -> Iterable[tuple[str, Any]]:
    """``(dotted path, value)`` for the root fields and one level of ``extra``."""
    for key, value in raw.items():
        if key == "extra" and isinstance(value, Mapping):
            for field, inner in value.items():
                yield f"extra.{field}", inner
        else:
            yield key, value


def sensitive_literal_fields(
    raw: Mapping[str, Any], store_sourced: Iterable[str]
) -> list[str]:
    """Sensitive fields of *raw* that carry a typed-in value.

    A field counts when it is sensitive (:func:`is_sensitive_field`), holds a
    non-empty string, is not a file reference, and is not in *store_sourced*
    (the paths whose value came from the secret store). Returns field paths
    only, sorted; never values.
    """
    sourced = set(store_sourced)
    found = [
        path
        for path, value in _flat_fields(raw)
        if is_sensitive_field(path)
        and path not in sourced
        and isinstance(value, str)
        and value.strip()
        and not value.strip().startswith(_FILE_REF_PREFIX)
    ]
    return sorted(found)


def store_sourced_fields(raw: Mapping[str, Any], bundle: Mapping[str, Any]) -> set[str]:
    """Paths in *raw* whose string value is a key of *bundle* (a ref the store resolved)."""
    return {
        path
        for path, value in _flat_fields(raw)
        if isinstance(value, str) and value in bundle
    }


# ---------------------------------------------------------------------------
# Enforcement
# ---------------------------------------------------------------------------


@dataclass(kw_only=True)
class SecretModeViolationError(CredentialRoutingError):
    """The workflow's credential config does not fit the deployment's secret mode.

    A routing refusal: the run cannot use this credential on this runtime
    whatever the source says, so the preflight gate blocks on it as it does
    on any :class:`CredentialRoutingError`, and the user fixes it by editing
    the workflow's credential (or the deployment's mode). Never retried.
    """

    code: ClassVar[str] = "INVALID_INPUT_SECRET_MODE"
    message: str = (
        "The workflow's credential config does not fit this runtime's secret mode."
    )
    field: str | None = "agent_json"


def enforce_secret_mode(
    mode: SecretMode | None,
    raw: Mapping[str, Any],
    *,
    store_sourced: Iterable[str] = (),
    declares_store_refs: bool = False,
    was_sealed: bool = False,
) -> None:
    """Refuse a credential config that the declared *mode* does not allow.

    No-op when *mode* is ``None`` (undeclared): today's behaviour.

    * ``enterprise`` / ``local`` -- every sensitive field must have come from
      the store (*store_sourced*); a typed-in value is refused.
    * ``atlan_vault`` -- the config must not point at a customer secret store
      (*declares_store_refs*), and typed-in sensitive values must have arrived
      sealed (*was_sealed*).

    Raises:
        SecretModeViolationError: Naming the offending fields, never values.
    """
    if mode is None:
        return
    if mode is SecretMode.ATLAN_VAULT:
        if declares_store_refs:
            raise SecretModeViolationError(
                message=(
                    "This runtime uses Atlan Vault, but the workflow's credential "
                    "points at a secret in a customer secret store."
                ),
                suggested_action=(
                    "Edit the workflow's credential and enter the values "
                    "directly, or switch the runtime to an enterprise secret "
                    "manager (secret_mode in its config.yaml)."
                ),
            )
        literals = sensitive_literal_fields(raw, ())
        if literals and not was_sealed:
            raise SecretModeViolationError(
                message=(
                    "This runtime uses Atlan Vault, but the sensitive field(s) "
                    f"{', '.join(literals)} arrived unsealed."
                ),
                suggested_action=(
                    "Contact Atlan support: credential sealing must be enabled "
                    "for this tenant before Atlan Vault mode can run."
                ),
            )
        return
    literals = sensitive_literal_fields(raw, store_sourced)
    if literals:
        raise SecretModeViolationError(
            message=(
                f"This runtime uses its {mode.label.lower()}, but the sensitive "
                f"field(s) {', '.join(literals)} carry a value typed into the "
                "workflow instead of a reference to a secret in the store."
            ),
            suggested_action=(
                "Store the value in the runtime's secret store and edit the "
                "workflow's credential to reference it."
            ),
        )
