"""CredentialResolver — resolves CredentialRef to typed Credential instances."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import msgspec

from application_sdk.credentials.envelope import open_agent_spec
from application_sdk.credentials.errors import (
    CredentialError,
    CredentialNotFoundError,
    CredentialParseError,
    CredentialRoutingError,
)
from application_sdk.credentials.registry import get_registry
from application_sdk.credentials.types import RawCredential
from application_sdk.errors import AppError, DependencyUnavailableError
from application_sdk.infrastructure.secrets import SecretNotFoundError
from application_sdk.observability.logger_adaptor import get_logger

if TYPE_CHECKING:
    from application_sdk.credentials.ref import CredentialRef
    from application_sdk.credentials.registry import CredentialTypeRegistry
    from application_sdk.credentials.types import Credential
    from application_sdk.infrastructure.secrets import SecretStore

__all__ = [
    "CredentialResolver",
]


logger = get_logger(__name__)


class CredentialResolver:
    """Resolves a CredentialRef to a typed Credential.

    Supports three resolution paths, selected by which field on the
    :class:`~application_sdk.credentials.ref.CredentialRef` is populated:

    1. **Agent path** (``agent_spec`` is non-None): Uses the typed
       :class:`AgentCredentialSpec`, fetches the bundle at ``secret-path`` via the injected
       :class:`SecretStore`, substitutes ref-keys for real values, and
       collapses dotted root keys into nested dicts.  See
       :mod:`application_sdk.credentials.agent` for the substitution
       contract.  Typed resolution uses the ``auth_type`` field on the
       spec when ``credential_type`` is empty.

    2. **GUID path** (``credential_guid`` is non-empty): Uses
       ``DaprCredentialVault.get_credentials(guid)`` to resolve
       platform-issued GUIDs from the upstream store. → if
       ``credential_type != "unknown"`` parses into typed Credential, otherwise
       wraps in ``RawCredential``.

    3. **Named path** (both routing fields empty): Calls
       ``secret_store.get(ref.name)`` → parses JSON → looks up parser in
       registry → returns typed Credential.
    """

    def __init__(
        self,
        secret_store: SecretStore,
        registry: CredentialTypeRegistry | None = None,
    ) -> None:
        self._secret_store = secret_store
        if registry is None:
            self._registry = get_registry()
        else:
            self._registry = registry

    async def resolve(self, ref: CredentialRef) -> Credential:
        """Resolve a CredentialRef to a typed Credential.

        Args:
            ref: The CredentialRef to resolve.

        Returns:
            A typed Credential instance.

        Raises:
            CredentialNotFoundError: If the credential cannot be found.
            CredentialParseError: If the JSON cannot be parsed.
            AppError: On the GUID path, a failure the credential vault
                classified (an outage, a throttle, an access denial, a
                malformed GUID), raised with its own retryability and audience.
        """
        ref = _open_sealed(ref)
        if ref.agent_spec:
            return await self._resolve_agent(ref)
        if ref.credential_guid:
            return await self._resolve_guid(ref)
        return await self._resolve_new(ref)

    async def resolve_raw(self, ref: CredentialRef) -> dict[str, Any]:
        """Resolve a CredentialRef to a raw dict.

        This bridge method lets clients that expect ``dict[str, Any]``
        consume a ``CredentialRef`` without rewriting their internals.

        Args:
            ref: The CredentialRef to resolve.

        Returns:
            The raw credential data as a dict.
        """
        ref = _open_sealed(ref)
        if ref.agent_spec:
            return await self._resolve_agent_raw(ref)
        if ref.credential_guid:
            return await self._resolve_by_guid(ref)
        raw_json = await self._fetch_raw_json(ref)
        return raw_json

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _resolve_new(self, ref: CredentialRef) -> Credential:
        data = await self._fetch_raw_json(ref)
        type_name = data.get("type", ref.credential_type)
        return self._registry.parse(type_name, data)

    async def _resolve_agent(self, ref: CredentialRef) -> Credential:
        """Resolve an agent-shape ref to a typed Credential.

        Falls back to the ``auth_type`` field on the agent spec
        when ``ref.credential_type`` is empty (the common case —
        ``CredentialRef.from_workflow_args`` does not populate
        ``credential_type`` for agent refs).
        """
        data = await self._resolve_agent_raw(ref)
        type_name = (
            ref.credential_type
            or (ref.agent_spec.auth_type if ref.agent_spec else "")
            or data.get("auth-type")
            or "unknown"
        )
        if type_name == "unknown":
            return RawCredential(data=data)
        # For typed parsing, pull the section matching the auth type if
        # present (e.g. data["basic"] for ``auth-type: "basic"``);
        # otherwise hand the whole flat dict to the registry parser.
        parser_input = data.get(type_name, data)
        return self._registry.parse(type_name, parser_input)

    async def _resolve_agent_raw(self, ref: CredentialRef) -> dict[str, Any]:
        """Resolve an agent-shape ref to a flat dict with ``extra`` nested."""
        from application_sdk.credentials.agent import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            resolve_agent_credential,
        )

        assert ref.agent_spec is not None  # guaranteed by caller
        return await resolve_agent_credential(ref.agent_spec, self._secret_store)

    async def _fetch_raw_json(self, ref: CredentialRef) -> dict[str, Any]:
        from application_sdk.infrastructure import (  # noqa: PLC0415 — circular: infrastructure imports observability which loads credentials transitively
            DAPR_SECRET_STORE_COMPONENT,
            retry_past_dapr_cold_start,
        )

        try:
            # Named-path fetch races the same cold Dapr sidecar the agent
            # bundle fetch does (application_sdk.credentials.agent) — share
            # its retry/one-shot-gate mechanics rather than failing fast on
            # a startup race this store call has no special handling for.
            raw = await retry_past_dapr_cold_start(
                lambda: self._secret_store.get(ref.name),
                description=f"Named credential fetch for '{ref.name}'",
                component=DAPR_SECRET_STORE_COMPONENT,
            )
        except SecretNotFoundError as exc:
            raise CredentialNotFoundError(ref.name) from exc
        # conformance: ignore[E004] re-raise only; wraps any unexpected fetch error into typed CredentialError and re-raises
        except Exception as exc:
            raise CredentialError(
                f"Failed to fetch credential '{ref.name}': {exc}",
                credential_name=ref.name,
                cause=exc,
            ) from exc

        try:
            data: dict[str, Any] = msgspec.json.decode(raw)
        except msgspec.DecodeError as exc:
            raise CredentialParseError(
                f"Credential '{ref.name}' is not valid JSON: {exc}",
                credential_name=ref.name,
                cause=exc,
            ) from exc

        return data

    async def _resolve_guid(self, ref: CredentialRef) -> Credential:
        data = await self._resolve_by_guid(ref)
        if ref.credential_type == "unknown":
            return RawCredential(data=data)
        return self._registry.parse(ref.credential_type, data)

    async def _resolve_by_guid(self, ref: CredentialRef) -> dict[str, Any]:
        """Resolve credentials by GUID via DaprCredentialVault.

        Fetches the non-secret credential config from the upstream object store
        (S3) and merges it with secrets from the Dapr secret store (Vault).
        This is the single resolution path for both production and local dev.
        """
        from application_sdk.infrastructure import (  # noqa: PLC0415 — optional dep: dapr (DaprCredentialVault is Dapr-only)
            AsyncDaprClient,
            DaprCredentialVault,
        )
        from application_sdk.infrastructure.credential_vault import (  # noqa: PLC0415 — optional dep: dapr (DaprCredentialVault is Dapr-only)
            CredentialVaultUnavailableError,
        )

        dapr_client = AsyncDaprClient()
        try:
            vault = DaprCredentialVault(dapr_client)
            result: dict[str, Any] = await vault.get_credentials(ref.credential_guid)
            return result
        except CredentialNotFoundError:
            raise
        except CredentialVaultUnavailableError as exc:
            # The vault's own verdict. Without a cause, or with
            # CredentialConfigNotFoundError, it is a missing or unreadable
            # config: a not-found. With a cause, it wraps a failure the vault
            # could not classify. A cause that is a retryable dependency outage
            # (e.g. a ColdStartRaceError from a CredentialVault implementation
            # that wraps one) must not become a non-retryable, user-facing
            # "credential not found", so the wrapper propagates.
            cause = exc.cause
            if (
                isinstance(cause, DependencyUnavailableError)
                and cause.effective_retryable
            ):
                raise
            raise CredentialNotFoundError(ref.credential_guid) from exc
        except AppError:
            # Classified where it happened and raised unchanged by the vault: a
            # secret-store access denial, a throttle, a store rejection, an
            # unreachable store, a malformed GUID. Collapsing it into
            # "credential not found" would replace its retryability and
            # audience: a throttle would fail the run at once and tell the user
            # their credential is missing.
            raise
        # conformance: ignore[E004] re-raise only; wraps any unexpected vault error into typed CredentialNotFoundError and re-raises
        except Exception as exc:
            raise CredentialNotFoundError(ref.credential_guid) from exc
        finally:
            await dapr_client.close()


def _open_sealed(ref: CredentialRef) -> CredentialRef:
    """*ref* with a sealed agent spec opened, here in the activity.

    Routing (workflow code) sends a sealed spec to the agent path unopened;
    whether it is populated is decided here, on the opened spec. A sealed
    name-only placeholder falls back to the GUID the ref carries, or is
    refused as a plaintext one is in agent mode. The opened ref stays in
    memory: never return it from an activity.

    Raises:
        AgentJsonKeyMismatchError: Sealed for a key this worker does not hold
            (retryable).
        CredentialParseError: The envelope does not open.
        CredentialRoutingError: The opened spec is a name-only placeholder and
            the ref carries no GUID.
    """
    spec = ref.agent_spec
    if spec is None or spec.sealed is None:
        return ref
    opened = open_agent_spec(spec)
    if opened.is_populated():
        return ref.model_copy(update={"agent_spec": opened, "credential_guid": ""})
    if ref.credential_guid:
        # The GUID route, as from_workflow_args builds it for a plaintext
        # placeholder: named by the GUID, an "unknown" (raw) type.
        return ref.model_copy(
            update={
                "agent_spec": None,
                "name": ref.name or ref.credential_guid,
                "credential_type": ref.credential_type or "unknown",
            }
        )
    raise CredentialRoutingError()
