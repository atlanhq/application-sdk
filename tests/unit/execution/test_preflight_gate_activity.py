"""Unit tests for the injected preflight-gate activity (``{app}:preflight``).

Separate from the SDR activity tests — the gate is its own module/concern.
This module covers the verdict and credential plumbing: the activity's core
paths, boot-time eligibility, named-credential resolution and the
connection-credential fallback. The outcome rows, attempt liveness and
persistence, and storage checks live in the sibling
``test_preflight_gate_activity_*.py`` modules.
"""

from __future__ import annotations

import warnings
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest import mock

import msgspec
import pytest

from application_sdk.app.base import AppContextError
from application_sdk.credentials.errors import (
    CredentialNotFoundError,
    CredentialRoutingError,
)
from application_sdk.credentials.ref import CredentialRef, CredentialResolvable
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import (
    AppPermissionDeniedError,
    AuthError,
    ColdStartRaceError,
    DependencyUnavailableError,
)
from application_sdk.execution._temporal.preflight_gate import (
    GATE_TIMEOUT_DEFAULT_SECONDS,
    PreflightGateInput,
    _config_from_snapshot,
    build_preflight_gate_activity,
    input_type_supports_gate,
    preflight_gate_activity_name,
    warn_if_partial,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.infrastructure.credential_vault import (
    CredentialVaultUnavailableError,
)
from tests.unit.execution._preflight_gate_activity_support import (
    _GATE,
    _gate,
    _StubHandler,
    _verdict_gate,
)

_UNSET = object()


def _resolver_by_guid(mapping: dict) -> mock.MagicMock:
    """Resolver whose resolve_raw returns/raises per the ref's credential_guid.

    A dict value is returned as the raw creds; an Exception value is raised
    (drives the not-found / outage taxonomy branches).
    """

    def _resolve(ref):
        if ref.credential_guid not in mapping:
            raise KeyError(
                f"unexpected guid {ref.credential_guid!r} — declare it in the mapping"
            )
        result = mapping[ref.credential_guid]
        if isinstance(result, Exception):
            raise result
        return result

    resolver = mock.MagicMock()
    resolver.resolve_raw = mock.AsyncMock(side_effect=_resolve)
    return resolver


@contextmanager
def _infra_patches(resolver: mock.MagicMock | None, *, secret_store: Any = _UNSET):
    """Patch get_infrastructure (with the given secret_store) and CredentialResolver."""
    fake_infra = mock.MagicMock()
    fake_infra.secret_store = (
        mock.MagicMock(name="SecretStore") if secret_store is _UNSET else secret_store
    )
    with ExitStack() as stack:
        stack.enter_context(
            mock.patch(f"{_GATE}.get_infrastructure", return_value=fake_infra)
        )
        if resolver is not None:
            stack.enter_context(
                mock.patch(f"{_GATE}.CredentialResolver", return_value=resolver)
            )
        yield


class TestPreflightGateActivity:
    def test_activity_name_is_app_namespaced(self) -> None:
        # Reads as a native workflow step ({app}:preflight), like the app's own
        # {app}:<task> activities — not a foreign sdr:/preflight: namespace.
        assert preflight_gate_activity_name("mysql") == "mysql:preflight"
        assert not preflight_gate_activity_name("mysql").startswith("sdr:")

    def test_gate_input_satisfies_credential_resolvable(self) -> None:
        assert isinstance(PreflightGateInput(), CredentialResolvable)

    async def test_gate_with_default_handler_proceeds(self) -> None:
        gate = _gate(DefaultHandler())
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.READY

    async def test_gate_resolves_guid_and_calls_handler_with_flattened_creds(
        self,
    ) -> None:
        handler = _StubHandler()
        gate = _gate(handler)

        resolver = mock.MagicMock()
        resolver.resolve_raw = mock.AsyncMock(
            return_value={"host": "db", "username": "u", "extra": {"role": "r"}}
        )
        with _infra_patches(resolver):
            result = await gate(
                PreflightGateInput(credential_guid="guid-123", entrypoint="crawl")
            )

        assert result.status is PreflightStatus.READY
        assert handler.preflight_input is not None
        seen = {c.key: c.value for c in handler.preflight_input.credentials}
        assert seen == {"host": "db", "username": "u", "extra.role": "r"}
        assert handler.preflight_input.entrypoint == "crawl"
        resolver.resolve_raw.assert_awaited_once()

    async def test_gate_without_routing_skips_resolution(self) -> None:
        handler = _StubHandler()
        gate = _gate(handler)
        with mock.patch(
            "application_sdk.execution._temporal.preflight_gate.CredentialResolver",
        ) as resolver_cls:
            await gate(PreflightGateInput())
        resolver_cls.assert_not_called()
        assert handler.preflight_input is not None
        assert handler.preflight_input.credentials == []

    async def test_gate_passes_enforced_per_attempt_timeout_budget(self) -> None:
        # timeout_seconds must carry the budget the gate actually enforces, not
        # the misleading 60s contract default — a handler sizing checks to the
        # field value would otherwise overrun and degrade to no_verdict. It is
        # net of credential resolution, so assert the bound rather than equality
        # (see test_preflight_gate_classification for the deduction itself).
        handler = _StubHandler()
        gate = _gate(handler)
        await gate(PreflightGateInput())
        assert handler.preflight_input is not None
        assert (
            0
            < handler.preflight_input.timeout_seconds
            <= (GATE_TIMEOUT_DEFAULT_SECONDS)
        )
        # Legacy single-credential path leaves the named-group map empty.
        assert handler.preflight_input.credentials_by_name == {}

    async def test_raises_when_secret_store_unavailable(self) -> None:
        # A ref exists but there is no secret store to resolve it — an infra
        # failure. Raise (routes to the workflow's fail-open) rather than call the
        # handler with empty creds and misattribute the block as AUTH.
        handler = _StubHandler()
        gate = _gate(handler)
        with _infra_patches(None, secret_store=None):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput(credential_guid="guid-123"))
        assert excinfo.value.type == "DependencyUnavailableError"
        assert (
            excinfo.value.details[0].category is FailureCategory.DEPENDENCY_UNAVAILABLE
        )
        assert handler.preflight_input is None  # bailed before calling the handler

    async def test_gate_clears_context_after_call(self) -> None:
        handler = _StubHandler()
        gate = _gate(handler)
        await gate(PreflightGateInput())
        with pytest.raises(AppContextError):
            _ = handler.context

    async def test_ready_returns_without_raising(self) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        result = await _verdict_gate(out)(PreflightGateInput())
        assert result is out

    async def test_partial_returns_without_raising(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[PreflightCheck(name="version", passed=False, message="old")],
        )
        result = await _verdict_gate(out)(PreflightGateInput())
        assert result is out

    async def test_not_ready_raises_with_typed_primary_and_all_checks(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="conn", passed=True),
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(
                        message="Auth failed", suggested_action="Rotate the credential"
                    ),
                ),
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput(entrypoint="crawl"))
        err = excinfo.value
        assert err.type == "PreflightFailed"
        assert err.non_retryable is True
        details = err.details[0]
        assert details.category is FailureCategory.AUTH
        assert details.code == "AUTH"
        assert details.audience is Audience.USER
        assert details.message == "Auth failed"
        assert details.suggested_action == "Rotate the credential"
        # details[1] carries every check (a failed activity has no result payload).
        names = [c["name"] for c in err.details[1]["checks"]]
        assert names == ["conn", "auth"]
        assert "Auth failed" in err.message

    async def test_not_ready_prefers_aggregate_output_error(self) -> None:
        # A non-fatal row sits ahead of the real cause in ``checks``. The handler
        # pinned the real cause on ``result.error``, so the block's primary detail
        # must come from there — not the first failed check with an error. Both
        # categories block a hard gate, so the block alone cannot tell them apart;
        # the category on details[0] does.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=AppPermissionDeniedError(
                message="Configured object store is not accessible.",
                suggested_action="Grant read and write access.",
            ),
            checks=[
                PreflightCheck(
                    name="secret",
                    passed=False,
                    error=AuthError(message="a soft secret-store row"),
                ),
                PreflightCheck(
                    name="objstore",
                    passed=False,
                    error=AppPermissionDeniedError(
                        message="Configured object store is not accessible."
                    ),
                ),
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        details = excinfo.value.details[0]
        # From result.error (PERMISSION), not the first check's AuthError.
        assert details.category is FailureCategory.PERMISSION
        assert details.suggested_action == "Grant read and write access."
        assert "Configured object store is not accessible." in excinfo.value.message

    async def test_not_ready_without_error_falls_back_to_precondition(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, message="bad creds")],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        details = excinfo.value.details[0]
        assert details.category is FailureCategory.PRECONDITION
        assert "bad creds" in details.message

    async def test_output_message_seeds_reason_over_per_check_join(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            message="Summary: 3 of 5 checks failed",
            checks=[PreflightCheck(name="auth", passed=False, message="auth down")],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        assert (
            excinfo.value.message == "Preflight failed: Summary: 3 of 5 checks failed"
        )
        assert "auth down" not in excinfo.value.message

    async def test_reason_joins_failed_check_messages_via_precedence(self) -> None:
        # error.message wins for the first check; check.message for the second.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, error=AuthError(message="auth down")
                ),
                PreflightCheck(name="net", passed=False, message="host unreachable"),
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        msg = excinfo.value.message
        assert msg.startswith("Preflight failed: ")
        assert "auth down" in msg
        assert "host unreachable" in msg
        assert "; " in msg

    async def test_block_details_survive_data_converter_round_trip(self) -> None:
        # details[1] is a new payload: a plain dict of per-check dumps whose nested
        # error embeds enum-bearing FailureDetails. In production these cross the
        # Temporal boundary through pydantic_data_converter; encode→decode here
        # catches any raw model/enum that would only fail on a live worker.
        from temporalio.contrib.pydantic import pydantic_data_converter

        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="conn", passed=True),
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(
                        message="Auth failed", suggested_action="Rotate the credential"
                    ),
                ),
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())

        pc = pydantic_data_converter.payload_converter
        restored = pc.from_payloads(pc.to_payloads(excinfo.value.details))

        auth = next(c for c in restored[1]["checks"] if c["name"] == "auth")
        assert auth["error"]["category"] == FailureCategory.AUTH.value
        assert auth["error"]["code"] == "AUTH"
        assert auth["error"]["audience"] == Audience.USER.value
        assert auth["error"]["message"] == "Auth failed"
        assert auth["error"]["suggested_action"] == "Rotate the credential"

    async def test_block_stamps_app_name_when_handler_error_omits_it(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        assert excinfo.value.details[0].app_name == "myapp"

    async def test_block_preserves_handler_supplied_app_name(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(message="x", app_name="custom-app"),
                )
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        assert excinfo.value.details[0].app_name == "custom-app"

    async def test_error_on_passed_check_not_selected_as_primary(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="ok", passed=True, error=AuthError(message="ignored")
                ),
                PreflightCheck(
                    name="perm",
                    passed=False,
                    error=AppPermissionDeniedError(message="denied"),
                ),
            ],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        details = excinfo.value.details[0]
        assert details.category is FailureCategory.PERMISSION
        assert details.message == "denied"

    def test_from_extraction_input_reads_routing_fields(self) -> None:
        class _Inp:
            extraction_method = "direct"
            credential_guid = "g-9"
            agent_json = None
            credential_ref = None

        gate_input = PreflightGateInput.from_extraction_input(_Inp(), "crawl")
        assert gate_input.credential_guid == "g-9"
        assert gate_input.entrypoint == "crawl"
        # No declared named refs -> empty mapping (legacy single-triple path).
        assert gate_input.credential_ref_fields == {}

    def test_from_extraction_input_reads_declared_credential_ref_fields(self) -> None:
        # A multi-credential app declares its named guid fields as a class
        # attribute; the gate carries them onto the envelope (secret-free).
        class _MultiInp:
            preflight_credential_refs: ClassVar[dict[str, str]] = {
                "api": "api_credential_guid",
                "object_store": "object_store_credential_guid",
            }
            extraction_method = "direct"
            credential_guid = ""
            agent_json = None
            credential_ref = None

        gate_input = PreflightGateInput.from_extraction_input(_MultiInp(), "crawl")
        assert gate_input.credential_ref_fields == {
            "api": "api_credential_guid",
            "object_store": "object_store_credential_guid",
        }

    def test_from_extraction_input_warns_when_refs_declared_as_field(
        self, gate_records
    ) -> None:
        # Misdeclaration guard: a multi-credential app that declares
        # preflight_credential_refs as a Pydantic *field* instead of a ClassVar
        # would silently fall back to the single-credential path (the class-level
        # read returns {}), blocking healthy runs. from_extraction_input must fall
        # back AND warn so the mistake is visible.
        from pydantic import BaseModel

        class _FieldDeclInput(BaseModel):
            preflight_credential_refs: dict[str, str] = {}

        gate_input = PreflightGateInput.from_extraction_input(
            _FieldDeclInput(), "crawl"
        )

        assert gate_input.credential_ref_fields == {}
        assert len(gate_records("WARNING")) == 1

    def test_from_extraction_input_degrades_on_unbuildable_metadata(self) -> None:
        # A custom input whose metadata can't fit the model must not raise —
        # the gate has to fail open before dispatch, not only during it.
        class _Inp:
            extraction_method = "direct"
            credential_guid = "g-9"
            agent_json = None
            credential_ref = None
            metadata = 12345  # not a mapping / BaseMetadataConfig

        gate_input = PreflightGateInput.from_extraction_input(_Inp(), "crawl")
        assert gate_input.entrypoint == "crawl"  # built, did not raise
        assert gate_input.credential_guid == "g-9"

    def test_from_extraction_input_stores_snapshot(self) -> None:
        # Gate now stores the raw model_dump() as extraction_snapshot so the
        # activity can build PreflightInput metadata in the activity frame, not
        # in the deterministic workflow context on replay.
        from pydantic import BaseModel

        class _Model(BaseModel):
            extraction_method: str = "direct"
            credential_guid: str = "g-9"
            agent_json: None = None
            credential_ref: None = None
            include_filter: dict = {}

            def model_dump(self, **kw):
                return {
                    "extraction_method": "direct",
                    "credential_guid": "g-9",
                    "agent_json": None,
                    "credential_ref": None,
                    "include_filter": {"^db$": ["^s$"]},
                }

        gate_input = PreflightGateInput.from_extraction_input(_Model(), "crawl")
        assert gate_input.extraction_snapshot.get("include_filter") == {"^db$": ["^s$"]}
        # Routing fields are still in the snapshot (excluded by _config_from_snapshot)
        assert "credential_guid" in gate_input.extraction_snapshot

    def test_from_extraction_input_snapshot_failure_degrades(self) -> None:
        # If model_dump() raises, snapshot is empty but the gate still builds.
        class _Inp:
            extraction_method = "direct"
            credential_guid = "g-9"
            agent_json = None
            credential_ref = None

            def model_dump(self, **kw) -> dict:
                raise RuntimeError("dump failed")

        gate_input = PreflightGateInput.from_extraction_input(_Inp(), "crawl")
        assert gate_input.entrypoint == "crawl"  # did not raise
        assert gate_input.extraction_snapshot == {}

    def test_from_extraction_input_degrades_on_pydantic_validation_failure(
        self,
    ) -> None:
        # An input field that won't fit PreflightGateInput (e.g. credential_ref
        # as a plain string rather than a CredentialRef) triggers ValidationError.
        # The gate must degrade, never raise — and degrade *only* the rejected
        # field: dropping the routing triple with it makes the gate resolve the
        # wrong credential, or none, and report a fail-open verdict nobody can
        # trace back to the offending field.
        class _Inp:
            extraction_method = "direct"
            credential_guid = "g-9"
            agent_json = None
            credential_ref = "not-a-CredentialRef"  # wrong type → ValidationError

        gate_input = PreflightGateInput.from_extraction_input(_Inp(), "crawl")
        assert gate_input.entrypoint == "crawl"  # built, did not raise
        assert gate_input.credential_ref is None  # the rejected field, dropped
        assert gate_input.extraction_method == "direct"  # routing survives
        assert gate_input.credential_guid == "g-9"

    def test_from_extraction_input_keeps_routing_past_a_placeholder_agent_json(
        self,
    ) -> None:
        # The live shape of this bug: AE replays the marketplace-package
        # placeholder blob onto a direct-mode run. It is not an agent reference
        # (``port`` is the spec's only non-str field), and it used to fail the
        # whole gate input — silently costing the gate its extraction_method and
        # credential_guid, so credential resolution degraded with no report.
        class _Inp:
            extraction_method = "direct"
            credential_guid = "g-9"
            agent_json: ClassVar[dict[str, str]] = {
                "agent-name": "agent-name",
                "host": "host",
                "port": "port",
                "secret-manager": "secret-manager",
            }
            credential_ref = None

        gate_input = PreflightGateInput.from_extraction_input(_Inp(), "crawl")
        assert gate_input.agent_json is None  # placeholder is not a reference
        assert gate_input.extraction_method == "direct"
        assert gate_input.credential_guid == "g-9"

    def test_from_extraction_input_normalizes_a_serialized_agent_json(self) -> None:
        # A custom input may still carry the raw wire value; the gate's field is
        # typed, so ingress normalisation happens here rather than at each reader.
        class _Inp:
            extraction_method = "agent"
            credential_guid = ""
            agent_json = msgspec.json.encode(
                {"agent-name": "acme", "secret-path": "arn:x", "port": 1521}
            ).decode()
            credential_ref = None

        gate_input = PreflightGateInput.from_extraction_input(_Inp(), "crawl")
        assert gate_input.agent_json is not None
        assert gate_input.agent_json.agent_name == "acme"
        assert gate_input.agent_json.port == 1521

    async def test_gate_mirrors_config_into_metadata_and_connection_config(
        self,
    ) -> None:
        # Handlers may read config from either metadata or connection_config; the
        # gate builds both from the snapshot, matching the HTTP /check path.
        handler = _StubHandler()
        gate = _gate(handler)

        await gate(
            PreflightGateInput(
                entrypoint="crawl",
                extraction_snapshot={"include-filter": {"^db$": ["^s$"]}},
            )
        )

        assert handler.preflight_input is not None
        assert handler.preflight_input.metadata.model_dump().get("include-filter") == {
            "^db$": ["^s$"]
        }
        assert handler.preflight_input.connection_config.model_dump().get(
            "include-filter"
        ) == {"^db$": ["^s$"]}

    def test_config_from_snapshot_excludes_routing_keys_and_adds_hyphen_variants(
        self,
    ) -> None:
        snapshot = {
            "extraction_method": "direct",
            "credential_guid": "g-9",
            "agent_json": None,
            "credential_ref": None,
            "include_filter": {"^db$": ["^s$"]},
            "connection_timeout": 30,
        }
        config = _config_from_snapshot(snapshot)
        # Routing keys must be absent
        for key in (
            "extraction_method",
            "credential_guid",
            "agent_json",
            "credential_ref",
        ):
            assert key not in config, f"Routing key {key!r} leaked into config"
        # Non-routing fields present with original and hyphenated names
        assert config.get("include_filter") == {"^db$": ["^s$"]}
        assert config.get("include-filter") == {"^db$": ["^s$"]}
        assert config.get("connection_timeout") == 30
        assert config.get("connection-timeout") == 30

    def test_config_from_snapshot_preserves_false_and_zero_drops_empties(self) -> None:
        snapshot = {
            "strict_mode": False,  # falsy but meaningful — must survive
            "retry_budget": 0,  # falsy but meaningful — must survive
            "temp_table_regex": "",  # genuinely empty — dropped
            "include_filter": {},  # genuinely empty — dropped
            "exclude_list": [],  # genuinely empty — dropped
            "scope": "public",  # truthy — survives
        }
        config = _config_from_snapshot(snapshot)
        assert config.get("strict_mode") is False
        assert config.get("strict-mode") is False
        assert config.get("retry_budget") == 0
        assert config.get("scope") == "public"
        for dropped in ("temp_table_regex", "include_filter", "exclude_list"):
            assert dropped not in config

    def test_config_from_snapshot_drops_named_credential_guid_fields(self) -> None:
        # Named-credential guid fields are refs, not form config — they must not
        # leak into metadata/connection_config the way the top-level triple can't.
        snapshot = {
            "api_credential_guid": "guid-a",
            "object_store_credential_guid": "guid-o",
            "scope": "public",
        }
        config = _config_from_snapshot(
            snapshot, ("api_credential_guid", "object_store_credential_guid")
        )
        assert "api_credential_guid" not in config
        assert "object_store_credential_guid" not in config
        assert config.get("scope") == "public"

    async def test_activity_uses_snapshot_to_build_preflight_metadata(self) -> None:
        # When extraction_snapshot is populated, the activity must derive metadata
        # from it (activity frame), not from input.metadata (workflow frame).
        handler = _StubHandler()
        gate = _gate(handler)

        await gate(
            PreflightGateInput(
                entrypoint="crawl",
                extraction_snapshot={
                    "extraction_method": "direct",
                    "credential_guid": "",
                    "include_filter": {"^db$": ["^s$"]},
                },
            )
        )

        assert handler.preflight_input is not None
        # include_filter (and its hyphenated variant) must appear via snapshot path
        assert handler.preflight_input.metadata.model_dump().get("include_filter") == {
            "^db$": ["^s$"]
        }
        assert handler.preflight_input.metadata.model_dump().get("include-filter") == {
            "^db$": ["^s$"]
        }


class TestInputTypeSupportsGate:
    """Boot-time eligibility check — mirrors the runtime CredentialResolvable guard."""

    def test_extraction_input_is_eligible(self) -> None:
        from application_sdk.templates.contracts import ExtractionInput

        assert input_type_supports_gate(ExtractionInput) is True

    def test_bare_input_is_not_eligible(self) -> None:
        from application_sdk.contracts.base import Input

        assert input_type_supports_gate(Input) is False

    def test_input_missing_a_routing_field_is_not_eligible(self) -> None:
        from application_sdk.contracts.base import Input

        # Declares two of the three CredentialResolvable fields — not enough.
        class _Partial(Input):
            credential_guid: str = ""
            extraction_method: str = ""

        assert input_type_supports_gate(_Partial) is False

    def test_non_model_type_is_not_eligible(self) -> None:
        assert input_type_supports_gate(str) is False


class TestPreflightGateMultiCredential:
    """Named-credential resolution on the gate path (multi-credential apps).

    The gate resolves each declared guid and applies ONE fail-open taxonomy:
    a confirmed outage propagates (workflow fails open); a genuinely absent
    credential becomes an empty group so the handler decides.
    """

    _FIELDS: ClassVar[dict[str, str]] = {
        "api": "api_credential_guid",
        "object_store": "object_store_credential_guid",
    }
    _SNAPSHOT: ClassVar[dict[str, str]] = {
        "api_credential_guid": "guid-a",
        "object_store_credential_guid": "guid-o",
    }

    def _input(self, **overrides) -> PreflightGateInput:
        return PreflightGateInput(
            entrypoint="crawl",
            credential_ref_fields=self._FIELDS,
            extraction_snapshot={**self._SNAPSHOT, **overrides},
        )

    async def test_resolves_each_named_ref_into_its_own_group(self) -> None:
        handler = _StubHandler()
        gate = _gate(handler)
        resolver = _resolver_by_guid(
            {"guid-a": {"token": "t"}, "guid-o": {"bucket": "b"}}
        )
        with _infra_patches(resolver):
            result = await gate(self._input())

        assert result.status is PreflightStatus.READY
        pi = handler.preflight_input
        assert pi is not None
        assert {c.key: c.value for c in pi.credentials_by_name["api"]} == {"token": "t"}
        assert {c.key: c.value for c in pi.credentials_by_name["object_store"]} == {
            "bucket": "b"
        }
        # Named path leaves the flat legacy list empty — handlers read the map.
        assert pi.credentials == []
        assert resolver.resolve_raw.await_count == 2

    async def test_not_found_group_is_empty_and_handler_still_runs(self) -> None:
        # A genuinely missing guid must not fail open and must not abort the gate;
        # the handler receives an empty group and decides the verdict itself.
        handler = _StubHandler()
        gate = _gate(handler)
        resolver = _resolver_by_guid(
            {"guid-a": {"token": "t"}, "guid-o": CredentialNotFoundError("guid-o")}
        )
        with _infra_patches(resolver):
            await gate(self._input())

        pi = handler.preflight_input
        assert pi is not None  # handler ran — not fail-open
        assert pi.credentials_by_name["object_store"] == []
        assert {c.key: c.value for c in pi.credentials_by_name["api"]} == {"token": "t"}

    async def test_outage_propagates_and_handler_is_not_called(self) -> None:
        # A confirmed dependency outage must propagate (→ workflow fail-open),
        # never be read as a bad credential and reach the handler.
        handler = _StubHandler()
        gate = _gate(handler)
        resolver = _resolver_by_guid(
            {"guid-a": DependencyUnavailableError(message="down", service="vault")}
        )
        with _infra_patches(resolver):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(self._input())
        assert excinfo.value.type == "DependencyUnavailableError"
        assert handler.preflight_input is None

    async def test_credential_vault_outage_propagates(self) -> None:
        # The only outage shape that escapes _resolve_by_guid is a
        # CredentialVaultUnavailableError whose cause is a ColdStartRaceError (resolver.py):
        # it must propagate out of the activity, not be swallowed to an empty
        # group and reach the handler as if the credential were merely absent.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            outage = CredentialVaultUnavailableError(
                message="vault unreachable",
                cause=ColdStartRaceError(message="cold start"),
            )
        handler = _StubHandler()
        gate = _gate(handler)
        resolver = _resolver_by_guid({"guid-a": outage, "guid-o": {"bucket": "b"}})
        with _infra_patches(resolver):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(self._input())
        assert excinfo.value.type == "CredentialVaultUnavailableError"
        assert excinfo.value.__cause__ is outage
        assert handler.preflight_input is None

    async def test_named_path_redacts_every_group_secret(self) -> None:
        # Redaction must be additive: bind_invocation_context receives the secret
        # from every named group, not just one source (pins the concatenation).
        handler = _StubHandler()
        gate = _gate(handler)
        resolver = _resolver_by_guid(
            {"guid-a": {"token": "t"}, "guid-o": {"bucket": "b"}}
        )
        with (
            _infra_patches(resolver),
            # The runner binds the handler's invocation context (FND-4113).
            mock.patch(
                "application_sdk.preflight.runner.bind_invocation_context"
            ) as bind,
        ):
            await gate(self._input())
        bound_values = {c.value for c in bind.call_args.args[1]}
        assert {"t", "b"} <= bound_values

    async def test_no_secret_store_raises_before_resolving(self) -> None:
        handler = _StubHandler()
        gate = _gate(handler)
        with _infra_patches(None, secret_store=None):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(self._input())
        assert excinfo.value.type == "DependencyUnavailableError"
        assert handler.preflight_input is None

    async def test_absent_guids_skip_resolution_with_empty_groups(
        self, gate_records
    ) -> None:
        # Fields declared but NO guids in the snapshot (e.g. automation-trigger
        # empty metadata) — resolve nothing, hand the handler empty groups, and
        # log at debug, not warning: all-absent is the benign no-credential path.
        handler = _StubHandler()
        gate = _gate(handler)
        with _infra_patches(None):
            await gate(
                PreflightGateInput(
                    credential_ref_fields=self._FIELDS,
                    extraction_snapshot={},
                )
            )
        pi = handler.preflight_input
        assert pi is not None
        assert pi.credentials_by_name == {"api": [], "object_store": []}
        assert gate_records("WARNING") == []
        assert len(gate_records("DEBUG")) == 1

    async def test_partial_missing_ref_warns_and_leaves_group_empty(
        self, gate_records
    ) -> None:
        # Some refs resolve and one guid field is absent — the likely-typo case:
        # warn (naming the missing field) and leave that group empty while the
        # resolved ref still populates. Fail-open behavior is unchanged.
        handler = _StubHandler()
        gate = _gate(handler)
        resolver = _resolver_by_guid({"guid-a": {"token": "t"}})
        with _infra_patches(resolver):
            await gate(
                PreflightGateInput(
                    credential_ref_fields=self._FIELDS,
                    extraction_snapshot={"api_credential_guid": "guid-a"},
                )
            )

        pi = handler.preflight_input
        assert pi is not None
        assert {c.key: c.value for c in pi.credentials_by_name["api"]} == {"token": "t"}
        assert pi.credentials_by_name["object_store"] == []
        (warning,) = gate_records("WARNING")
        assert warning["extra"]["missing_refs"] == {
            "object_store": "object_store_credential_guid"
        }


def test_gate_module_import_does_not_load_obstore() -> None:
    """Importing the gate module must not pull obstore into its import set.

    The gate is imported inside the Temporal workflow sandbox
    (``workflow.unsafe.imports_passed_through()``); every storage import in the
    module is deliberately lazy so the heavy obstore extension (and
    ``storage.ops``, which imports it at module load) only loads in the
    activity frame. A fresh interpreter proves it — this suite's own imports
    would mask the leak in-process.
    """
    import subprocess
    import sys

    code = (
        "import sys; "
        "import application_sdk.execution._temporal.preflight_gate; "
        "assert 'obstore' not in sys.modules, 'obstore leaked'; "
        "assert 'application_sdk.storage.ops' not in sys.modules, 'ops leaked'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr


class TestPartialDeprecation:
    def test_partial_verdict_emits_the_sdk_deprecation_notice(self) -> None:
        with pytest.warns(DeprecationWarning, match="removed in v3.40.0"):
            warn_if_partial(PreflightOutput(status=PreflightStatus.PARTIAL))

    def test_supported_verdicts_stay_silent(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            warn_if_partial(PreflightOutput(status=PreflightStatus.READY))
            warn_if_partial(PreflightOutput(status=PreflightStatus.NOT_READY))


class TestGateFallsBackToConnectionCredentialGuid:
    """A miner input carries its credential GUID only on the connection."""

    @staticmethod
    def _miner_input(**overrides: Any) -> Any:
        from application_sdk.templates.contracts.sql_query import (
            QueryExtractionInput,
        )

        payload: dict[str, Any] = {
            "connection": {
                "typeName": "Connection",
                "attributes": {
                    "qualifiedName": "default/postgres/1",
                    "name": "example",
                    "defaultCredentialGuid": "conn-guid",
                },
            },
        }
        payload.update(overrides)
        return QueryExtractionInput.model_validate(payload)

    @staticmethod
    def _plain(**fields: Any) -> Any:
        base: dict[str, Any] = {
            "extraction_method": "",
            "credential_guid": "",
            "agent_json": None,
            "credential_ref": None,
            "connection": None,
        }
        base.update(fields)
        return SimpleNamespace(**base)

    def test_ae_wire_connection_supplies_the_guid(self) -> None:
        gate_input = PreflightGateInput.from_extraction_input(
            self._miner_input(), "mine"
        )
        assert gate_input.credential_guid == "conn-guid"
        ref = CredentialRef.resolve_or_none(gate_input)
        assert ref is not None
        assert ref.credential_guid == "conn-guid"

    def test_query_history_method_routes_the_connection_guid(self) -> None:
        # The miner names its extraction kind in extraction_method; the GUID
        # must still route, not raise.
        inp = self._plain(
            extraction_method="query_history",
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}},
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert CredentialRef.resolve(gate_input).credential_guid == "conn-guid"

    def test_explicit_credential_guid_wins(self) -> None:
        gate_input = PreflightGateInput.from_extraction_input(
            self._miner_input(credential_guid="explicit"), "mine"
        )
        assert gate_input.credential_guid == "explicit"

    def test_prebuilt_credential_ref_wins(self) -> None:
        ref = CredentialRef(name="r", credential_type="basic", credential_guid="ref-g")
        inp = self._plain(
            credential_ref=ref,
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}},
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.credential_guid == ""
        assert gate_input.credential_ref is not None
        assert gate_input.credential_ref.credential_guid == "ref-g"

    def test_agent_json_wins(self) -> None:
        inp = self._plain(
            extraction_method="agent",
            agent_json={"agent-name": "acme", "secret-path": "arn:x"},
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}},
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.credential_guid == ""
        assert gate_input.agent_json is not None

    def test_agent_mode_without_agent_json_is_refused_not_sent_to_the_vault(
        self,
    ) -> None:
        inp = self._plain(
            extraction_method="agent",
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}},
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.credential_guid == ""
        # Refused, as the tasks refuse it (FND-6133): not None, which ran the
        # gate with no credential, and not the connection's vault GUID.
        with pytest.raises(CredentialRoutingError):
            CredentialRef.resolve_or_none(gate_input)

    def test_declared_named_refs_skip_the_fallback(self) -> None:
        class _MultiInp:
            preflight_credential_refs: ClassVar[dict[str, str]] = {
                "api": "api_credential_guid"
            }
            extraction_method = ""
            credential_guid = ""
            agent_json = None
            credential_ref = None
            connection: ClassVar[dict[str, dict[str, str]]] = {
                "attributes": {"defaultCredentialGuid": "conn-guid"}
            }

        gate_input = PreflightGateInput.from_extraction_input(_MultiInp(), "mine")
        assert gate_input.credential_guid == ""

    @pytest.mark.parametrize("key", ["agent_name", "agent-name"])
    def test_agent_name_hint_skips_the_fallback(self, key: str) -> None:
        inp = self._plain(
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}}
        )
        inp.model_dump = lambda mode="json": {key: "acme"}
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.credential_guid == ""

    def test_placeholder_agent_json_still_falls_back(self) -> None:
        # AE replays the marketplace placeholder onto direct runs; it is not an
        # agent reference, so it must not switch the fallback off.
        inp = self._plain(
            agent_json={
                "agent-name": "agent-name",
                "host": "host",
                "port": "port",
                "secret-manager": "secret-manager",
            },
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}},
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.credential_guid == "conn-guid"

    def test_non_string_extraction_method_does_not_break_the_gate(self) -> None:
        inp = self._plain(
            extraction_method=42,
            connection={"attributes": {"defaultCredentialGuid": "conn-guid"}},
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.entrypoint == "mine"  # built, did not raise
        assert gate_input.credential_guid == "conn-guid"

    def test_snake_case_attribute_is_read(self) -> None:
        inp = self._plain(
            connection=SimpleNamespace(
                attributes=SimpleNamespace(default_credential_guid="snake-guid")
            )
        )
        gate_input = PreflightGateInput.from_extraction_input(inp, "mine")
        assert gate_input.credential_guid == "snake-guid"

    @pytest.mark.parametrize(
        "connection",
        [
            None,
            {},
            {"attributes": None},
            {"attributes": {"defaultCredentialGuid": ""}},
            {"attributes": {"defaultCredentialGuid": 42}},
            SimpleNamespace(),
        ],
    )
    def test_no_readable_guid_means_no_credential(self, connection: Any) -> None:
        gate_input = PreflightGateInput.from_extraction_input(
            self._plain(connection=connection), "mine"
        )
        assert gate_input.credential_guid == ""
        assert CredentialRef.resolve_or_none(gate_input) is None

    @pytest.mark.parametrize("mode", [PreflightGateMode.HARD, PreflightGateMode.SOFT])
    async def test_deleted_connection_credential_is_treated_like_an_explicit_one(
        self, mode: PreflightGateMode
    ) -> None:
        # Before the fallback, an input with only a connection GUID reached the
        # gate with no credential at all. Now a deleted default credential is a
        # provable absence, judged exactly as a deleted explicit credential_guid.
        async def _outcome(gate_input: PreflightGateInput) -> tuple[str, Any]:
            handler = DefaultHandler()
            gate = build_preflight_gate_activity(handler, app_name="myapp", mode=mode)
            resolver = _resolver_by_guid({"gone": CredentialNotFoundError("gone")})
            with _infra_patches(resolver), warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                try:
                    result = await gate(gate_input)
                except ApplicationError as exc:
                    return "raised", exc.details[0].category
            return "returned", result.status

        via_connection = PreflightGateInput.from_extraction_input(
            self._plain(connection={"attributes": {"defaultCredentialGuid": "gone"}}),
            "mine",
        )
        explicit = PreflightGateInput.from_extraction_input(
            self._plain(credential_guid="gone"), "mine"
        )
        assert via_connection.credential_guid == "gone"
        assert await _outcome(via_connection) == await _outcome(explicit)

    def test_entrypoint_input_is_not_changed(self) -> None:
        inp = self._miner_input()
        PreflightGateInput.from_extraction_input(inp, "mine")
        assert inp.credential_guid == ""
        attrs = inp.model_dump(mode="json", by_alias=True)["connection"]["attributes"]
        assert attrs["defaultCredentialGuid"] == "conn-guid"


class TestAMisroutedInputIsAVerdictNotPlumbing:
    """FND-6133: a ``CredentialRoutingError`` is a fact about the run's input.

    The tasks refuse the same input with the same error, so failing open would
    only move the failure past the gate. Like a provable credential absence, it
    blocks in hard mode and reads ``NOT_READY`` in soft mode; the vault is
    never asked.
    """

    @staticmethod
    def _misrouted() -> PreflightGateInput:
        # Agent mode with no spec, and a GUID that used to be read instead.
        return PreflightGateInput(extraction_method="agent", credential_guid="g-1")

    async def test_hard_mode_blocks_with_the_routing_error(self) -> None:
        resolver = _resolver_by_guid({})
        gate = build_preflight_gate_activity(
            DefaultHandler(), app_name="myapp", mode=PreflightGateMode.HARD
        )
        with _infra_patches(resolver), pytest.raises(ApplicationError) as caught:
            await gate(self._misrouted())
        # The deliberate block, not the plumbing error that fails open.
        assert caught.value.type == "PreflightFailed"
        assert caught.value.details[0].category is FailureCategory.INVALID_INPUT
        assert caught.value.details[0].code.endswith(CredentialRoutingError.code)
        resolver.resolve_raw.assert_not_called()

    async def test_soft_mode_reports_not_ready(self) -> None:
        resolver = _resolver_by_guid({})
        gate = build_preflight_gate_activity(
            DefaultHandler(), app_name="myapp", mode=PreflightGateMode.SOFT
        )
        with _infra_patches(resolver):
            result = await gate(self._misrouted())
        assert result.status is PreflightStatus.NOT_READY
        resolver.resolve_raw.assert_not_called()


class TestAnUntypedReturnIsAnAppFault:
    """FND-4113: the runner enforces the handler's typed output.

    A handler that returns something other than a ``PreflightOutput`` used to
    crash the gate after the call and fail the run open as plumbing. It is the
    handler's own fault, so it now reads as an unverifiable source, like a
    handler that raised.
    """

    async def test_soft_mode_reports_an_unverifiable_source(
        self, capture_preflight_outcomes
    ) -> None:
        from application_sdk.observability.logger_adaptor import (
            GATE_CLASSIFICATION_KEY,
        )

        class _Untyped(DefaultHandler):
            async def preflight_check(self, input: Any) -> Any:
                return {"status": "READY"}

        gate = build_preflight_gate_activity(
            _Untyped(), app_name="myapp", mode=PreflightGateMode.SOFT
        )
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        (check,) = result.checks
        assert check.error is not None
        assert check.error.category is FailureCategory.INTERNAL
        assert "not a PreflightOutput" in check.error.message
        assert (
            capture_preflight_outcomes.one[GATE_CLASSIFICATION_KEY]
            == "source_unverifiable"
        )
