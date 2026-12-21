"""Dapr-backed credential vault for GUID-based runtime credential resolution.

Fetches credential config from S3 via Dapr binding, then resolves secret
references via the Dapr secret store.
"""

import asyncio
import copy
import re
from enum import Enum
from typing import Any

import msgspec
from typing_extensions import deprecated

from application_sdk import _deprecation
from application_sdk._env import dapr_components_path
from application_sdk.common.backoff import Backoff, Jitter, RetryExhausted, retry_async
from application_sdk.errors import AppError
from application_sdk.errors.leaves import (  # noqa: F401 — DaprSidecarUnreachableError is a re-export kept for importers of this module (shipped surface)
    ColdStartRaceError,
    DaprSidecarUnreachableError,
    InvalidInputError,
)
from application_sdk.infrastructure._dapr.client import (
    DaprBinding,
    classify_secret_fetch_error,
    dapr_error_detail,
    is_dapr_transport_unavailable,
)
from application_sdk.infrastructure._dapr.http import (
    DAPR_UPSTREAM_BINDING_COMPONENT,
    AsyncDaprClient,
    retry_past_dapr_cold_start,
)
from application_sdk.infrastructure._secret_utils import process_secret_data
from application_sdk.infrastructure._single_key_probe import probe_single_keys
from application_sdk.infrastructure.bindings import (
    BindingError,  # noqa: F401 — deprecated name kept importable from this module (shipped surface); removed with the class in v4.0
    BindingResponse,
    BindingUnavailableError,
)
from application_sdk.infrastructure.credential_vault import (
    CredentialConfigNotFoundError,
    CredentialVaultUnavailableError,
)
from application_sdk.infrastructure.secrets import (  # noqa: F401 — the two outage types are re-exports kept for importers of this module (shipped surface)
    SecretNotFoundError,
    SecretStoreUnavailableError,
    SecretStoreUnreachableError,
)
from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)

# Allowlist: UUIDs, hex strings, and similar safe identifiers.
_SAFE_GUID_RE = re.compile(r"[a-zA-Z0-9_-]+")

# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


#: Dapr binding error messages that mean the requested key is absent.
#: Azure Blob's binding answers a GET for a missing blob with HTTP 500 and
#: "blob not found" (or the storage error code ``BlobNotFound``); the AWS S3
#: binding maps ``NoSuchKey`` to "object not found", and other S3-backed
#: bindings pass ``NoSuchKey`` through. The GCP bucket binding maps a 404 to
#: "object not found" on current Dapr, but older daprd releases wrap the Go
#: client's ``storage.ErrObjectNotExist`` ("storage: object doesn't exist"),
#: and the raw GCS JSON API says "No such object: <bucket>/<key>". A 5xx
#: alone cannot tell any of these apart from a sidecar that is still
#: starting, so the body decides. A missing *bucket* or *container* is a
#: misconfiguration, not a missing key, and deliberately does not match.
_MISSING_OBJECT_RE = re.compile(
    r"blob not found|object not found|BlobNotFound|NoSuchKey"
    r"|specified (?:blob|key) does not exist"
    r"|object doesn'?t exist|object does not exist|No such object",
    re.IGNORECASE,
)


#: Nominal backoff before each re-read of a credential config the object store
#: said was absent (so ``len`` extra reads, ~17s total). A not-found can be
#: transient, e.g. a gateway pod answering 404 before its routes load, so it
#: gets a short ladder of its own instead of the cold-start budget.
_MISSING_CONFIG_RETRY_DELAYS_SECONDS: tuple[float, ...] = (2.0, 5.0, 10.0)

#: The re-read ladder. ``Jitter.SPREAD`` keeps each delay's mean at its step
#: (the gateway still needs those seconds to load its routes) while spreading
#: the workers that all hit the same restarting gateway, so they do not
#: re-read in lockstep. Same shape as the storage layer's handling of that
#: gateway's "no Route matched" 404.
_MISSING_CONFIG_BACKOFF = Backoff(
    steps=_MISSING_CONFIG_RETRY_DELAYS_SECONDS, jitter=Jitter.SPREAD
)


class _ConfigNotYetReadError(Exception):
    """One read of the credential config came back without data.

    Internal to the re-read ladder: raised so :func:`retry_async` walks it,
    and never escapes the vault (the give-up hook replaces it).
    """


def _is_vault_outage(exc: AppError) -> bool:
    """Whether wrapping *exc* in :class:`CredentialVaultUnavailableError` keeps its meaning.

    True only when the wrapper would route the failure the same way: a
    dependency outage, owned by the platform, that a retry may fix. Anything
    else (an access denial, a definitive store rejection) must leave the vault
    as itself, or its caller would retry a denial or blame the platform for it.
    """
    wrapper = CredentialVaultUnavailableError
    return (
        type(exc).category is wrapper.category
        and type(exc).audience is wrapper.audience
        and exc.effective_retryable
    )


def _is_missing_object_error(exc: BaseException) -> bool:
    """True if *exc* is an object-store binding saying the key does not exist."""
    detail = dapr_error_detail(exc) if isinstance(exc, Exception) else None
    return detail is not None and _MISSING_OBJECT_RE.search(detail) is not None


class _CredentialSource(str, Enum):
    DIRECT = "direct"
    AGENT = "agent"


class _SecretMode(Enum):
    MULTI_KEY = "multi-key"
    SINGLE_KEY = "single-key"


def _resolve_credentials(
    credential_config: dict[str, Any], secret_data: dict[str, Any]
) -> dict[str, Any]:
    """Substitute secret references in *credential_config* with values from *secret_data*."""
    credentials = copy.deepcopy(credential_config)
    for key, value in list(credentials.items()):
        if isinstance(value, str) and value in secret_data:
            credentials[key] = secret_data[value]
    if "extra" in credentials and isinstance(credentials["extra"], dict):
        for key, value in list(credentials["extra"].items()):
            if isinstance(value, str) and value in secret_data:
                credentials["extra"][key] = secret_data[value]
    return credentials


# ---------------------------------------------------------------------------
# DaprCredentialVault
# ---------------------------------------------------------------------------


class DaprCredentialVault:
    """Dapr-backed credential vault for GUID-based runtime credential resolution.

    Fetches a credential config record from the upstream object store (S3 via
    Dapr binding), then resolves secret references within it via the Dapr
    secret store.
    """

    def __init__(
        self,
        client: AsyncDaprClient,
        *,
        upstream_binding_name: str | None = None,
        secret_store_name: str | None = None,
    ) -> None:
        # Deferred import: circular dependency with constants module
        from application_sdk.constants import (  # noqa: PLC0415 — cold path: only on credential resolution
            DEPLOYMENT_OBJECT_STORE_NAME,
            SECRET_STORE_NAME,
            UPSTREAM_OBJECT_STORE_NAME,
        )

        self._client = client
        if upstream_binding_name is not None:
            credential_binding = upstream_binding_name
        else:
            # Mirror App.upload()/download(): use the upstream store when it is
            # configured (component YAML present), fall back to the deployment
            # store otherwise.  Heracles writes credential configs to whichever
            # store the app is pointed at; in non-SDR / local / CI environments
            # that is the deployment store.
            from pathlib import Path  # noqa: PLC0415 — cold path

            from application_sdk.storage.binding import (  # noqa: PLC0415 — circular: storage/__init__.py loads sibling modules
                is_binding_configured,
            )

            components_dir = Path(dapr_components_path())
            upstream_configured = is_binding_configured(
                UPSTREAM_OBJECT_STORE_NAME, components_dir=components_dir
            )
            credential_binding = (
                UPSTREAM_OBJECT_STORE_NAME
                if upstream_configured
                else DEPLOYMENT_OBJECT_STORE_NAME
            )
        self._upstream = DaprBinding(client, credential_binding)
        self._secret_store_name: str = secret_store_name or SECRET_STORE_NAME

    async def get_credentials(self, credential_guid: str) -> dict[str, Any]:
        """Resolve the full credential dict for *credential_guid*.

        1. Fetches the credential config JSON from the upstream S3 store
           (path: ``persistent-artifacts/apps/{app}/credentials/{guid}/config.json``).
        2. Determines the secret resolution mode (multi-key or single-key).
        3. Fetches secrets from the Dapr secret store.
        4. Returns the merged credential dict.

        Raises:
            InvalidInputError: If *credential_guid* contains characters outside
                ``[a-zA-Z0-9_-]`` (not retryable: the same GUID fails the same
                way on every attempt).
            AppError: A failure already classified where it happened that is
                not a retryable platform outage, raised unchanged so its
                category, audience and retryability reach the caller: a
                secret-store access denial
                (:class:`~application_sdk.infrastructure.secrets.SecretStoreAccessDeniedError`)
                or a store rejection
                (a non-retryable :class:`~application_sdk.infrastructure.secrets.SecretStoreError`).
            CredentialConfigNotFoundError: The object store confirmed the
                credential config is absent.
            CredentialVaultUnavailableError: A retryable platform outage (an
                unreachable store or sidecar, a throttle, a store failure),
                an empty reply, or an error no layer below classified. A
                classified outage is its ``cause``, keeping its retryability.
        """
        try:
            credential_config = await self._fetch_credential_config(credential_guid)

            credential_source_str = credential_config.get(
                "credentialSource", _CredentialSource.DIRECT.value
            )
            try:
                credential_source = _CredentialSource(credential_source_str)
            except ValueError:
                logger.warning(
                    "Unknown credentialSource=%r; defaulting to DIRECT",
                    credential_source_str,
                    exc_info=True,
                )
                credential_source = _CredentialSource.DIRECT

            secret_path = credential_config.get("secret-path")

            if credential_source == _CredentialSource.DIRECT or secret_path:
                mode = _SecretMode.MULTI_KEY
            else:
                mode = _SecretMode.SINGLE_KEY

            secret_data: dict[str, Any] = {}

            if mode == _SecretMode.MULTI_KEY:
                key_to_fetch = (
                    secret_path
                    if credential_source == _CredentialSource.AGENT
                    else credential_guid
                )
                logger.debug("Fetching multi-key secret: %s", key_to_fetch)
                # No local swallow: _get_secret already treats a definitively
                # absent bundle as {} (expected — not every credential has
                # one); anything else (a cold-start race, a genuine store
                # rejection) propagates to the except Exception below and
                # becomes a typed CredentialVaultUnavailableError, rather than being
                # silently downgraded to "no secrets" the way it used to be.
                secret_data = await self._get_secret(key_to_fetch)
            else:
                secret_data = await self._fetch_single_key_secrets(credential_config)

            if credential_source == _CredentialSource.DIRECT:
                credential_config.update(secret_data)
                return credential_config
            else:
                return _resolve_credentials(credential_config, secret_data)

        except CredentialVaultUnavailableError:
            raise
        except AppError as e:
            # Already classified where it happened (the secret classifier, the
            # cold-start retry, the binding). Wrapping it would replace its
            # category, audience and retryability with this wrapper's class
            # defaults: a denied fetch would leave as a retryable outage. So
            # only a failure the wrapper describes truthfully, a retryable
            # platform dependency outage, is wrapped; everything else leaves
            # unchanged.
            if not _is_vault_outage(e):
                raise
            raise CredentialVaultUnavailableError(
                message=f"Failed to resolve credentials for {credential_guid}",
                credential_guid=credential_guid,
                cause=e,
            ) from e
        # conformance: ignore[E004] outer re-raise wraps unclassified failures into CredentialVaultUnavailableError; no logging needed here
        except Exception as e:
            # No ``{e}`` in the message: the cause is chained, and an HTTP
            # error's text can carry the request URL with the raw secret key.
            raise CredentialVaultUnavailableError(
                message=f"Failed to resolve credentials for {credential_guid}",
                credential_guid=credential_guid,
                cause=e,
            ) from e

    async def _fetch_credential_config(self, credential_guid: str) -> dict[str, Any]:
        """Fetch the credential config JSON from the upstream object store.

        Retries a cold-start race via :func:`retry_past_dapr_cold_start`,
        same as :meth:`_get_secret` — this is typically the *first* Dapr
        call ``get_credentials()`` makes (before the secret-store fetch), so
        it races the identical cold sidecar. A transport/5xx failure here is
        reclassified as a :class:`ColdStartRaceError` (via
        :func:`~application_sdk.infrastructure._dapr.client.is_dapr_transport_unavailable`,
        the same predicate :func:`~application_sdk.infrastructure._dapr.client.classify_secret_fetch_error`
        uses) so :meth:`get_credentials`'s caller can tell a transient outage
        apart from a genuinely-missing config — without this, a cold-start
        race here would be indistinguishable from "no config" and get
        collapsed into a non-retryable ``CredentialNotFoundError``.

        A binding 5xx whose Dapr error body says the key does not exist (Azure
        Blob's "blob not found", S3's "object not found" or ``NoSuchKey``) is
        the missing-config answer, not an outage. That answer, like an empty
        response, is re-read on the short
        :data:`_MISSING_CONFIG_RETRY_DELAYS_SECONDS` ladder and then fails
        with "No credential config found" and the attempt count, instead of
        being retried for the cold-start budget.

        Raises:
            InvalidInputError: If the GUID contains unsafe characters.
            CredentialConfigNotFoundError: If the object store confirmed no
                config exists for the GUID.
            CredentialVaultUnavailableError: If the store returned only empty
                replies.
        """
        import os  # noqa: PLC0415 — cold path: only on local dev path

        # Deferred imports: circular dependency with constants and storage modules
        from application_sdk.constants import (  # noqa: PLC0415 — cold path: only on credential resolution
            APPLICATION_NAME,
            STATE_STORE_PATH_TEMPLATE,
            TEMPORARY_PATH,
        )
        from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: storage.ops imports execution-related modules
            normalize_key,
        )

        # Validate before interpolation to prevent path traversal.
        if not _SAFE_GUID_RE.fullmatch(credential_guid):
            raise InvalidInputError(
                message=f"Invalid credential GUID — must match [a-zA-Z0-9_-]+: {credential_guid!r}",
                field="credential_guid",
                constraint="[a-zA-Z0-9_-]+",
            )

        raw_path = os.path.join(
            TEMPORARY_PATH,
            STATE_STORE_PATH_TEMPLATE.format(
                application_name=APPLICATION_NAME,
                state_type="credentials",
                id=credential_guid,
            ),
        )
        normalized_key = normalize_key(raw_path)

        data = msgspec.json.encode({"key": normalized_key})
        metadata = {
            "key": normalized_key,
            "fileName": normalized_key,
            "blobName": normalized_key,
        }

        async def _fetch() -> BindingResponse | None:
            """Return ``None`` only for the object store's explicit not-found."""
            try:
                return await self._upstream.invoke("get", data=data, metadata=metadata)
            except BindingUnavailableError as exc:
                # The "no config" answer, re-read on the short ladder below
                # rather than the cold-start budget, which would delay the
                # failure and relabel it as an unreachable sidecar.
                if exc.cause is not None and _is_missing_object_error(exc.cause):
                    return None
                if exc.cause is not None and is_dapr_transport_unavailable(exc.cause):
                    # str() of a dropped connection (e.g. ReadError) is empty,
                    # so name the cause by type as well.
                    raise ColdStartRaceError(
                        message=(
                            "Upstream credential-config store unreachable: "
                            f"{type(exc.cause).__name__} {exc.cause}"
                        ).rstrip(),
                        cause=exc.cause,
                    ) from exc
                raise

        # An empty successful reply also arrives as data=None (DaprBinding
        # maps b"" to None) but is not the store confirming absence, so it
        # keeps the generic, fail-open vault error.
        saw_empty_reply = False

        async def _read_config() -> dict[str, Any]:
            nonlocal saw_empty_reply
            # A transport error or any other 5xx raises out of the ladder on
            # the cold-start path; only the not-found answer is re-read here.
            response = await retry_past_dapr_cold_start(
                _fetch,
                description=f"Credential-vault config fetch for '{credential_guid}'",
                component=DAPR_UPSTREAM_BINDING_COMPONENT,
            )
            if response is not None:
                if response.data is not None:
                    return msgspec.json.decode(response.data)
                saw_empty_reply = True
            raise _ConfigNotYetReadError(
                "credential config absent or empty on this read"
            )

        def _give_up(exhausted: RetryExhausted) -> Exception:
            nominal_seconds = sum(_MISSING_CONFIG_RETRY_DELAYS_SECONDS)
            if saw_empty_reply:
                return CredentialVaultUnavailableError(
                    message=f"No credential config read for GUID {credential_guid} from upstream store "
                    f"(empty reply within {exhausted.attempts} attempts over "
                    f"{nominal_seconds:.0f}s)",
                    credential_guid=credential_guid,
                )
            return CredentialConfigNotFoundError(
                message=f"No credential config found for GUID {credential_guid} in upstream store "
                f"(object store answered not-found on {exhausted.attempts} attempts over "
                f"{nominal_seconds:.0f}s)",
                credential_guid=credential_guid,
            )

        return await retry_async(
            _read_config,
            backoff=_MISSING_CONFIG_BACKOFF,
            retry_if=lambda exc: isinstance(exc, _ConfigNotYetReadError),
            on_giveup=_give_up,
            sleep=asyncio.sleep,
        )

    async def _get_secret(
        self,
        secret_key: str,
        component_name: str | None = None,
        *,
        log_label: str | None = None,
    ) -> dict[str, Any]:
        """Fetch and process a secret from the Dapr secret store.

        Retries a cold-start race via :func:`retry_past_dapr_cold_start` and
        classifies failures via the shared
        :func:`~application_sdk.infrastructure._dapr.client.classify_secret_fetch_error`
        (transport/5xx = unreachable, retried; 4xx = definitive rejection,
        not retried) instead of collapsing every failure into a single
        non-retryable error the way this used to — that made a transient
        sidecar race here indistinguishable from "no secret", so callers
        had no way to retry it and silently proceeded with an incomplete
        credential instead.

        ``log_label`` overrides ``secret_key`` in the retry-warning log
        description — pass a hashed label when ``secret_key`` is a ref-key
        (single-key mode) so its raw value, which encodes secret-store
        topology, never lands in WARNING logs (mirrors
        :mod:`application_sdk.credentials.agent`'s single-key probe).

        Returns ``{}`` when the key is definitively absent from the store,
        or in local-environment deployments to avoid secret store
        dependency during development.
        """
        from application_sdk.constants import (  # noqa: PLC0415 — cold path: only on credential resolution
            DEPLOYMENT_NAME,
            LOCAL_ENVIRONMENT,
        )

        if DEPLOYMENT_NAME == LOCAL_ENVIRONMENT:
            return self._get_local_secret(secret_key)

        store = component_name or self._secret_store_name

        async def _fetch() -> dict[str, str]:
            try:
                result = await self._client.get_secret(store_name=store, key=secret_key)
            # conformance: ignore[E004] re-raises as typed SecretStore(Unavailable)Error via the shared classifier; cause chain preserved
            except Exception as e:
                raise classify_secret_fetch_error(secret_key, e) from e
            if not result:
                raise SecretNotFoundError(secret_key)
            return result

        try:
            result = await retry_past_dapr_cold_start(
                _fetch,
                description=(
                    f"Credential-vault secret fetch for '{log_label or secret_key}'"
                ),
                # Gate by the Dapr component actually called: a component_name
                # override is a different store, whose answer says nothing
                # about the default one (and vice versa). The default name,
                # "secretstore", is DAPR_SECRET_STORE_COMPONENT, so the default
                # path still shares the gate with the agent and resolver paths.
                component=store,
            )
        except SecretNotFoundError:
            # DEBUG, label only, no exc_info (FND-4279): an absent key is an
            # expected answer in single-key mode (each literal field is
            # probed), and the exception's str() and chained httpx URL both
            # carry the raw key that log_label exists to keep out of logs.
            logger.debug(
                "Secret %s definitively absent from store; returning empty credential",
                log_label or secret_key,
            )
            return {}
        return process_secret_data(result)

    def _get_local_secret(self, secret_key: str) -> dict[str, Any]:
        """Read secret from the local secrets file for development.

        All secrets are stored in a single ``./local/dapr/secrets/secrets.json``
        file keyed by guid. No user input in filenames.
        """
        from pathlib import Path  # noqa: PLC0415 — cold path: only on local dev path

        secrets_file = Path(".", "local", "dapr", "secrets", "secrets.json")
        if not secrets_file.exists():
            logger.debug("No local secrets file found")
            return {}
        try:
            all_secrets = msgspec.json.decode(secrets_file.read_bytes())
            secret = all_secrets.get(secret_key, {})
            if not secret:
                logger.debug("No local secret for key %s", secret_key)
            return secret
        # conformance: ignore[E004] exc_info=True already present on the logger.debug call below
        except Exception:
            logger.debug(
                "Failed to read local secret file for key %s",
                secret_key,
                exc_info=True,
            )
            return {}

    async def _fetch_single_key_secrets(
        self, credential_config: dict[str, Any]
    ) -> dict[str, Any]:
        """Fetch secrets in single-key mode — one lookup per string field value.

        Probing, classification and redaction are shared with the agent-shape
        resolver via
        :func:`~application_sdk.infrastructure._single_key_probe.probe_single_keys`.
        A definitively-absent key is skipped (:meth:`_get_secret` returns
        ``{}``). An outage or a recognised throttle stops resolution.

        Single-key mode only runs for agent-sourced configs (direct configs
        always fetch one bundle by GUID), so the store probed here is the
        customer's SDR store. Heracles turns an SDR's agent_json into such a
        config for Test Authentication, preflight and metadata calls. A store
        refusal therefore keeps the value, with a WARNING: this is the same
        deprecated, time-boxed bridge as the agent_json path (FND-4407), since
        the probe can't tell a plain value from a ref-key either.

        Each probe's *inner* keys merge into one dict in **candidate order**, so
        a key returned by two probes is last-writer-wins with serial probing's
        tiebreak.

        Raises:
            SecretStoreError: If a probe hit an outage (the subtypes
                :class:`SecretStoreUnavailableError` /
                :class:`SecretStoreUnreachableError`). Any store answer,
                throttles included, keeps the value as SDK <= 3.49 did.
                Hash-labelled.
        """
        logger.debug("Single-key mode: fetching secrets per field")

        async def _fetch(value: str, label: str) -> dict[str, Any]:
            return await self._get_secret(value, log_label=label)

        resolved = await probe_single_keys(
            _single_key_candidates(credential_config),
            _fetch,
            keep_value_on_store_answer=True,
        )

        collected: dict[str, Any] = {}
        for _, single_secret in resolved:
            for k, v in single_secret.items():
                if v is None or v == "":
                    continue
                collected[k] = v
        return collected


def _single_key_candidates(credential_config: dict[str, Any]) -> list[str]:
    """Ordered, de-duplicated field values to probe as secret keys.

    Collected up-front because the probes run concurrently — a ``seen`` set
    mutated per-probe would race. Order matters: the caller merges in candidate
    order to keep inner-key collisions resolving as they did when serial.

    No literal-key exemption, unlike the ``credentials/agent.py`` sibling: this
    path's config keys are v2 camelCase, so ``_LITERAL_KEYS`` would not match,
    and inventing a set here risks skipping a field some deployment does use as
    a ref-key. With probes overlapping the extra lookups are cheap.
    """
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(value: Any) -> None:
        if isinstance(value, str) and value.strip() and value not in seen:
            seen.add(value)
            candidates.append(value)

    for field, value in credential_config.items():
        if isinstance(value, str):
            _add(value)
        elif field == "extra" and isinstance(value, dict):
            for extra_value in value.values():
                _add(extra_value)

    return candidates


@deprecated(
    "create_dapr_credential_vault is deprecated; construct "
    "DaprCredentialVault(client, ...) directly. Will be removed in v4.0.0."
)
def create_dapr_credential_vault(
    client: AsyncDaprClient,
    *,
    upstream_binding_name: str | None = None,
    secret_store_name: str | None = None,
) -> "DaprCredentialVault":
    """Create a Dapr-backed credential vault.

    Args:
        client: Dapr client instance.
        upstream_binding_name: Dapr binding component for the credential config store.
            Defaults to ``UPSTREAM_OBJECT_STORE_NAME`` when its component YAML is
            present (SDR / production), otherwise falls back to
            ``DEPLOYMENT_OBJECT_STORE_NAME`` (local / CI / non-SDR).
        secret_store_name: Dapr secret store component name.
            Defaults to the ``SECRET_STORE_NAME`` constant.

    Returns:
        Configured DaprCredentialVault.
    """
    return DaprCredentialVault(
        client,
        upstream_binding_name=upstream_binding_name,
        secret_store_name=secret_store_name,
    )


#: name -> (replacement, why). The shared sentence and the removal version live
#: in __getattr__ below.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "DAPR_SECRET_STORE_COMPONENT": (
        "application_sdk.infrastructure.DAPR_SECRET_STORE_COMPONENT",
        "it was only ever re-exported here as a side effect of an import",
    ),
    "env_str": (
        "application_sdk.common._env.env_str",
        "it was only ever re-exported here as a side effect of an import",
    ),
}


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)
