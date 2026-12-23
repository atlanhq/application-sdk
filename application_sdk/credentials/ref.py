"""CredentialRef — secret-free frozen Pydantic model for identifying credentials."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict
from typing_extensions import deprecated

from application_sdk._logging import get_logger
from application_sdk.credentials.spec import AgentCredentialSpec

__all__ = [
    "GUID_ROUTED_EXTRACTION_METHODS",
    "AgentCredentialSpec",
    "CredentialRef",
    "CredentialResolvable",
    "api_key_ref",
    "atlan_api_token_ref",
    "atlan_oauth_client_ref",
    "basic_ref",
    "bearer_token_ref",
    "certificate_ref",
    "git_ssh_ref",
    "git_token_ref",
    "legacy_credential_ref",
    "oauth_client_ref",
]


@runtime_checkable
class CredentialResolvable(Protocol):
    """Protocol for inputs that carry credential routing fields.

    Any Pydantic model (e.g. ``ExtractionInput``) that declares these
    three fields satisfies this protocol automatically.
    """

    extraction_method: str
    credential_guid: str
    agent_json: AgentCredentialSpec | None


logger = get_logger(__name__)

GUID_ROUTED_EXTRACTION_METHODS: frozenset[str] = frozenset(
    {"direct", "query_history", "s3"}
)
"""``extraction_method`` values :meth:`CredentialRef.resolve` routes by GUID.

``direct`` is the credential-routing value. ``query_history`` and ``s3`` are a
miner's extraction-approach values: they say where query history is read from,
and the run still authenticates with its database credential. An allowlist, so
a value nobody has classified raises instead of being guessed at.
"""


class CredentialRef(BaseModel, frozen=True):
    """A reference to a credential in the secret store.

    This is a secret-free identifier — it contains no sensitive data itself.
    Use a :class:`~application_sdk.credentials.resolver.CredentialResolver`
    to turn a :class:`CredentialRef` into a typed
    :class:`~application_sdk.credentials.types.Credential` (or a raw dict
    via ``resolver.resolve_raw``).

    ``CredentialRef`` is the single typed identifier for every credential
    resolution flow.  Its populated field tells the resolver which path
    to take:

    * ``agent_spec`` non-empty → v3 agent-shape inline resolution.  The
      spec describes *how* to look up the credential from an external
      secret manager (e.g. AWS Secrets Manager).  The resolver fetches
      the bundle at ``secret-path`` via the injected
      :class:`~application_sdk.infrastructure.secrets.SecretStore`,
      substitutes ref-keys for real values, and returns the result.
    * ``credential_guid`` non-empty → GUID resolution, the route every
      direct-mode (non-agent) extraction takes.  The resolver reads the
      platform-issued credential through ``DaprCredentialVault``: the
      non-secret config from the object store merged with its secrets
      from the secret store.
    * neither → named-path resolution via ``secret_store.get(name)``
      with registry-based typed parsing.
    """

    model_config = ConfigDict(frozen=True)

    name: str = ""
    """Secret store key or human-readable name for this credential.

    Empty when resolution goes through ``agent_spec`` — in that case
    the secret-store key lives inside the spec (``secret_path``).
    """

    credential_type: str = ""
    """Type identifier used to look up the parser in the registry
    (e.g. ``"basic"``, ``"api_key"``).

    Optional for the ``resolve_raw`` path (agent + GUID both
    return raw dicts regardless of type).  Required for the typed
    ``resolve`` path — for agent refs the resolver falls back to the
    ``auth_type`` field on the spec when ``credential_type``
    is empty.
    """

    store_name: str = "default"
    """Which secret store to use (for multi-store setups)."""

    credential_guid: str = ""
    """Platform-issued credential GUID — non-empty triggers GUID resolution path."""

    agent_spec: AgentCredentialSpec | None = None
    """Typed agent credential spec — non-None triggers v3 agent resolution.

    Parsed from the ``agent_json`` workflow field.  Contains the typed
    envelope (``agent_name``, ``secret_path``, ``auth_type``, …) plus
    any connector-specific dotted keys in ``model_extra``.
    """

    def __repr__(self) -> str:
        # Intentionally terse — agent_spec and credential_guid are
        # logged separately when useful; we don't want the whole spec
        # blob in every repr.
        agent_flag = "<agent>" if self.agent_spec else ""
        guid_flag = f"guid={self.credential_guid[:8]}…" if self.credential_guid else ""
        extras = " ".join(x for x in (agent_flag, guid_flag) if x)
        return (
            f"CredentialRef("
            f"name={self.name!r}, "
            f"credential_type={self.credential_type!r}, "
            f"store_name={self.store_name!r}"
            f"{' ' + extras if extras else ''}"
            f")"
        )

    # ------------------------------------------------------------------
    # Factory — build the right ref from workflow input
    # ------------------------------------------------------------------

    @classmethod
    def resolve(cls, source: CredentialResolvable) -> CredentialRef:
        """Resolve a :class:`CredentialRef` from a workflow input.

        Routes to agent resolution (via ``agent_json``) or direct GUID
        resolution (via ``credential_guid``) based on ``extraction_method``.
        Input must satisfy :class:`CredentialResolvable` — ``ExtractionInput``
        and subclasses work automatically.

        ``extraction_method="agent"`` routes to the agent spec; the methods in
        :data:`GUID_ROUTED_EXTRACTION_METHODS` route by GUID. Besides
        ``direct``, that set holds the miner values that put a non-credential
        axis in the same field — ``query_history`` or ``s3`` says where query
        history is read from, and the run still needs its database credential.
        Any other value raises, so a misspelled or unsupported mode is refused
        rather than read as ``direct``. Agent mode stays strict too: an
        unpopulated ``agent_json`` raises even when a GUID is present, rather
        than silently sending an agent run to the vault.

        Args:
            source: A model satisfying :class:`CredentialResolvable` with
                ``extraction_method``, ``agent_json``, and
                ``credential_guid`` attributes.

        Returns:
            A :class:`CredentialRef` with exactly one routing field populated.

        Raises:
            CredentialResolvableTypeError: If *source* does not satisfy :class:`CredentialResolvable`.
            CredentialRoutingError: If no routable credential source is present.
        """
        if not isinstance(source, CredentialResolvable):
            from application_sdk.credentials.errors import (  # noqa: PLC0415
                CredentialResolvableTypeError,
            )

            raise CredentialResolvableTypeError()

        method = (source.extraction_method or "direct").strip().lower()
        agent = source.agent_json

        # A sealed spec routes to the agent here, unopened: workflow code never
        # opens it. The resolver opens it in the activity and refuses a sealed
        # name-only placeholder there, as this refuses a plaintext one.
        agent_populated = agent is not None and agent.is_populated()

        if method == "agent" and agent_populated:
            return cls(agent_spec=agent)

        guid = source.credential_guid or ""
        if method in GUID_ROUTED_EXTRACTION_METHODS and guid:
            return _guid_credential_ref(guid)

        from application_sdk.credentials.errors import (  # noqa: PLC0415
            CredentialRoutingError,
        )

        raise CredentialRoutingError()

    @classmethod
    def resolve_or_none(cls, source: CredentialResolvable) -> CredentialRef | None:
        """Resolve a :class:`CredentialRef`, or ``None`` when the input names none.

        Prefers a ref the source already carries on its ``credential_ref``
        attribute. Returns ``None`` only when the source names no credential at
        all: no ``credential_guid``, no ``extraction_method="agent"`` and no
        populated ``agent_json`` (e.g. a source-less app input). Anything else
        routes through the strict :meth:`resolve`, the same reader
        :func:`~application_sdk.credentials.routing.route_credentials` uses, and
        its errors propagate: a misrouted input (agent mode with an empty or
        placeholder spec, or an unknown ``extraction_method``) raises
        :class:`~application_sdk.credentials.errors.CredentialRoutingError`
        rather than being sent to the vault GUID.

        Shared by the extraction task path and the injected preflight gate, so
        the gate refuses the same inputs the tasks refuse.

        Raises:
            CredentialRoutingError: The input names a credential that cannot
                be routed.
            CredentialResolvableTypeError: The input names a credential only
                through an agent signal but is not :class:`CredentialResolvable`.
        """
        prebuilt = getattr(source, "credential_ref", None)
        if prebuilt is not None:
            return prebuilt
        return _route_named_credential(source)

    @classmethod
    @deprecated(
        "CredentialRef.from_workflow_args is deprecated; use "
        "CredentialRef.resolve(input) instead, passing the typed Input itself "
        "(a dict-only caller validates it first: "
        "CredentialRef.resolve(ExtractionInput.model_validate(workflow_args))) "
        "— resolve routes on extraction_method, where this falls through to "
        "the GUID. Will be removed in v4.0.0.",
        category=DeprecationWarning,
    )
    def from_workflow_args(cls, workflow_args: dict[str, Any]) -> CredentialRef:
        """Build a :class:`CredentialRef` from a Temporal workflow payload.

        .. deprecated::
            Use :meth:`CredentialRef.resolve` instead. This method has
            loose routing (falls through to GUID regardless of
            extraction_method). Removed in v4.0.0.

            ``resolve`` takes a :class:`CredentialResolvable` model, not a
            dict. Pass the task's typed Input itself rather than its
            ``model_dump()``; a caller holding only the dict validates it
            first, e.g.
            ``CredentialRef.resolve(ExtractionInput.model_validate(workflow_args))``.
            ``extraction_method`` then defaults to ``"direct"``, and an
            ``agent_json`` JSON string is parsed to a spec.

        This is the canonical adapter for the Atlan Argo marketplace
        template contract.  It inspects ``extraction_method``,
        ``agent_json``, and ``credential_guid`` on the payload and
        returns a ref with exactly one routing field populated.

        Routing rules:

        +-----------------------+-------------+------------------+-------------+
        | extraction_method     | agent_json  | credential_guid  | Route       |
        +=======================+=============+==================+=============+
        | ``"agent"``           | populated   | any              | agent       |
        +-----------------------+-------------+------------------+-------------+
        | ``"agent"``           | empty/``{}``| set              | GUID        |
        +-----------------------+-------------+------------------+-------------+
        | anything else         | any         | set              | GUID        |
        +-----------------------+-------------+------------------+-------------+
        | (none applies)        |             |                  | ValueError  |
        +-----------------------+-------------+------------------+-------------+

        ``extraction_method`` is case-insensitive and trimmed.
        ``agent_json`` may arrive as a JSON string (raw wire format from
        Argo), a ``dict`` (already-parsed Input field), or an
        :class:`~application_sdk.credentials.spec.AgentCredentialSpec`
        instance.  All are normalised to a typed spec on the returned ref.

        Args:
            workflow_args: The Temporal workflow input dict — typically
                obtained via ``input.model_dump()`` in a task or
                orchestrator.

        Returns:
            A :class:`CredentialRef` with exactly one routing field
            populated (``agent_spec`` or ``credential_guid``), except for a
            sealed ``agent_json``, which carries the GUID too: the resolver
            opens the spec and falls back to the GUID when it holds only a
            name, as a plaintext name-only spec does here.

        Raises:
            ValueError: If no routable credential source is present.
        """
        from application_sdk.credentials.ingress import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
            normalize_agent_json,
        )

        method = (workflow_args.get("extraction_method") or "").strip().lower()

        # Raw workflow args, so agent_json may still be a JSON string, a dict, a
        # spec, or a placeholder. One ingress normaliser owns all of that.
        spec = normalize_agent_json(workflow_args.get("agent_json"))
        guid = workflow_args.get("credential_guid") or ""
        if method == "agent" and spec is not None and spec.is_populated():
            if spec.sealed is not None:
                # Decided once the resolver opens it, which falls back to the
                # GUID carried here if it turns out to be a placeholder.
                return cls(agent_spec=spec, credential_guid=guid)
            return cls(agent_spec=spec)

        if guid:
            return cls(
                name=guid,
                credential_type="unknown",
                credential_guid=guid,
            )

        from application_sdk.credentials.errors import (  # noqa: PLC0415 — credentials/__init__.py loads sibling modules
            CredentialRoutingError,
        )

        raise CredentialRoutingError()


# ---------------------------------------------------------------------------
# Factory functions — produce CredentialRef with the correct credential_type
# ---------------------------------------------------------------------------


def api_key_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for an API key credential."""
    return CredentialRef(name=name, credential_type="api_key", store_name=store_name)


def basic_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for a basic (username/password) credential."""
    return CredentialRef(name=name, credential_type="basic", store_name=store_name)


def bearer_token_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for a bearer token credential."""
    return CredentialRef(
        name=name, credential_type="bearer_token", store_name=store_name
    )


def oauth_client_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for an OAuth client credential."""
    return CredentialRef(
        name=name, credential_type="oauth_client", store_name=store_name
    )


def certificate_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for a certificate credential."""
    return CredentialRef(
        name=name, credential_type="certificate", store_name=store_name
    )


def git_ssh_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for a Git SSH credential."""
    return CredentialRef(name=name, credential_type="git_ssh", store_name=store_name)


def git_token_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for a Git token (PAT/deploy token) credential."""
    return CredentialRef(name=name, credential_type="git_token", store_name=store_name)


def atlan_api_token_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for an Atlan API token credential."""
    return CredentialRef(
        name=name, credential_type="atlan_api_token", store_name=store_name
    )


def atlan_oauth_client_ref(name: str, *, store_name: str = "default") -> CredentialRef:
    """Create a CredentialRef for an Atlan OAuth client credential."""
    return CredentialRef(
        name=name, credential_type="atlan_oauth_client", store_name=store_name
    )


def _guid_credential_ref(guid: str, credential_type: str = "unknown") -> CredentialRef:
    """Build the GUID-routed :class:`CredentialRef` for a platform-issued GUID.

    The SDK's own constructor for the ``credential_guid`` route — used by
    :meth:`CredentialRef.resolve`, :meth:`CredentialRef.resolve_or_none` and the
    templates' fallback for an input that carries a GUID but no prebuilt
    ``credential_ref``. Private so the SDK can build a GUID ref without going
    through the deprecated public :func:`legacy_credential_ref`.
    """
    return CredentialRef(
        name=guid, credential_type=credential_type, credential_guid=guid
    )


def _names_a_credential(source: object) -> bool:
    """Whether the input names a credential: a GUID, agent mode, or an agent spec.

    Agent mode counts on its own: an ``extraction_method="agent"`` run with an
    empty spec is a misroute, and must reach the strict resolver to be refused
    rather than be read as naming no credential. An unpopulated spec (the AE's
    name-only placeholder) does not count: AE replays it onto direct runs. A
    sealed spec does not count either: outside agent mode it is never routed,
    and in agent mode the mode already counts.
    """
    if getattr(source, "credential_guid", ""):
        return True
    method = getattr(source, "extraction_method", "")
    if isinstance(method, str) and method.strip().lower() == "agent":
        return True
    agent = getattr(source, "agent_json", None)
    return (
        isinstance(agent, AgentCredentialSpec)
        and agent.sealed is None
        and agent.is_populated()
    )


def _route_named_credential(source: object) -> CredentialRef | None:
    """The one strict reader of an input's GUID / agent channels.

    ``None`` when the input names no credential (:func:`_names_a_credential`).
    Otherwise :meth:`CredentialRef.resolve`, whose errors propagate. An input
    that is not :class:`CredentialResolvable` (no ``agent_json`` field) but has a
    ``credential_guid`` gets a GUID ref. Shared by
    :meth:`CredentialRef.resolve_or_none` (the preflight gate and
    ``SqlApp.resolve_credential_ref``) and
    :func:`~application_sdk.credentials.routing.route_credentials`, so every
    route reads one input the same way.
    """
    if not _names_a_credential(source):
        return None
    guid: str = getattr(source, "credential_guid", "") or ""
    if isinstance(source, CredentialResolvable) or not guid:
        # A non-resolvable input with only an agent signal raises
        # CredentialResolvableTypeError here, naming the missing fields.
        return CredentialRef.resolve(source)  # pyright: ignore[reportArgumentType]
    return _guid_credential_ref(guid)


@deprecated(
    "legacy_credential_ref is deprecated; use CredentialRef.resolve(input) "
    "instead, which routes a direct-mode input to the same GUID ref. "
    "Will be removed in v4.0.0.",
    category=DeprecationWarning,
)
def legacy_credential_ref(guid: str, credential_type: str = "unknown") -> CredentialRef:
    """Create a CredentialRef from a platform-issued credential GUID.

    .. deprecated::
        Use :meth:`CredentialRef.resolve` instead, which routes a direct-mode
        input to this same GUID ref. Removed in v4.0.0. The GUID route itself is
        supported; only this public constructor is going away.
    """
    return _guid_credential_ref(guid, credential_type)
