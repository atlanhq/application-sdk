"""Unit tests for credential input routing (FND-2949)."""

from __future__ import annotations

from typing import ClassVar

import pytest
from pydantic import BaseModel, Field, ValidationError

from application_sdk.app.context import AppContext
from application_sdk.contracts.base import Input
from application_sdk.credentials import (
    CredentialMap,
    CredentialRef,
    InlineCredentials,
    ResolvedCredentials,
    expand_dotted_keys,
    find_prebuilt_credential_ref,
    flatten_dotted_keys,
    normalize_inline_credentials,
    route_credentials,
)
from application_sdk.credentials.errors import (
    CredentialParseError,
    CredentialResolvableTypeError,
    CredentialRoutingError,
)
from application_sdk.credentials.spec import AgentCredentialSpec
from application_sdk.execution._temporal.preflight_gate import PreflightGateInput
from application_sdk.templates.contracts.sql_metadata import ExtractionInput
from application_sdk.testing import MockCredentialStore

_AGENT_SPEC = AgentCredentialSpec.model_validate(
    {
        "agent-name": "some-agent",
        "secret-manager": "awssecretmanager",
        "secret-path": "atlan/dev/test",
        "auth-type": "basic",
    }
)


class _AppInput(Input):
    """Shape of a toolkit-generated connector input."""

    credential_guid: str = ""
    extraction_method: str = "direct"
    agent_json: AgentCredentialSpec | None = None
    demo_credential: CredentialRef | None = None
    credentials: InlineCredentials = Field(default_factory=list)


class _TaskInput(Input):
    credential_ref: CredentialRef | None = None
    inline_credentials: CredentialMap = Field(default_factory=dict)


class _SourceLessInput(BaseModel):
    """No ``agent_json`` field, so not ``CredentialResolvable``."""

    credential_guid: str = ""
    credentials: InlineCredentials = Field(default_factory=list)


def _ref(name: str) -> CredentialRef:
    return CredentialRef(name=name, credential_type="basic")


# ---------------------------------------------------------------------------
# flatten_dotted_keys
# ---------------------------------------------------------------------------


class TestFlattenDottedKeys:
    def test_nested_sections_become_dotted_keys(self) -> None:
        nested = {"host": "h", "extra": {"client_id": "c", "auth": {"mode": "m"}}}
        assert flatten_dotted_keys(nested) == {
            "host": "h",
            "extra.client_id": "c",
            "extra.auth.mode": "m",
        }

    def test_flat_input_is_unchanged(self) -> None:
        flat = {"host": "h", "extra.client_id": "c"}
        assert flatten_dotted_keys(flat) == flat

    def test_round_trips_with_expand_dotted_keys(self) -> None:
        nested = {"host": "h", "port": 443, "extra": {"a": "1", "b": {"c": True}}}
        assert expand_dotted_keys(flatten_dotted_keys(nested)) == nested

    def test_two_paths_to_one_key_raise(self) -> None:
        with pytest.raises(ValueError, match=r"'extra\.a' is given twice"):
            flatten_dotted_keys({"extra.a": 1, "extra": {"a": 2}})

    def test_a_key_that_is_another_keys_parent_raises(self) -> None:
        # expand_dotted_keys would keep ``host`` and silently drop ``host.name``.
        with pytest.raises(ValueError, match="'host' is both a value and the parent"):
            flatten_dotted_keys({"host": "h", "host.name": "n"})
        with pytest.raises(ValueError, match="'host' is both a value and the parent"):
            flatten_dotted_keys({"host.name": "n", "host": "h"})

    def test_sibling_prefixes_are_not_parents(self) -> None:
        assert flatten_dotted_keys({"host": "h", "hostname": "n"}) == {
            "host": "h",
            "hostname": "n",
        }

    def test_non_string_key_raises(self) -> None:
        with pytest.raises(ValueError, match="must be strings"):
            flatten_dotted_keys({"extra": {1: "x"}})  # type: ignore[dict-item]


# ---------------------------------------------------------------------------
# Contract types
# ---------------------------------------------------------------------------


class TestCredentialContractTypes:
    def test_types_pass_payload_safety(self) -> None:
        # Defining an Input subclass runs the payload-safety validator; the
        # module-level _AppInput/_TaskInput above would already have raised.
        assert "credentials" in _AppInput.model_fields
        assert "inline_credentials" in _TaskInput.model_fields

    def test_credential_map_flattens_a_nested_dict(self) -> None:
        task = _TaskInput(inline_credentials={"extra": {"client_id": "c"}})  # type: ignore[arg-type]
        assert task.inline_credentials == {"extra.client_id": "c"}

    def test_credential_map_keeps_float(self) -> None:
        assert _TaskInput(inline_credentials={"timeout": 1.5}).inline_credentials == {
            "timeout": 1.5
        }

    def test_credential_map_refuses_a_structured_value(self) -> None:
        with pytest.raises(ValidationError):
            _TaskInput(inline_credentials={"scopes": ["a", "b"]})  # type: ignore[dict-item]

    def test_inline_credentials_accepts_pairs_and_nested_dict(self) -> None:
        pairs = _AppInput(credentials=[{"key": "host", "value": "h"}])
        assert pairs.credentials == [{"key": "host", "value": "h"}]
        nested = _AppInput(credentials={"extra": {"a": "1"}})  # type: ignore[arg-type]
        assert nested.credentials == {"extra.a": "1"}


# ---------------------------------------------------------------------------
# normalize_inline_credentials
# ---------------------------------------------------------------------------


class TestNormalizeInlineCredentials:
    def test_pairs_keep_dotted_keys(self) -> None:
        pairs = [
            {"key": "host", "value": "h"},
            {"key": "extra.client_id", "value": "c"},
        ]
        assert normalize_inline_credentials(pairs) == {
            "host": "h",
            "extra.client_id": "c",
        }

    def test_nested_dict_pairs_and_json_extra_land_on_the_same_keys(self) -> None:
        expected = {"host": "h", "extra.client_id": "c"}
        assert (
            normalize_inline_credentials(
                [
                    {"key": "host", "value": "h"},
                    {"key": "extra.client_id", "value": "c"},
                ]
            )
            == expected
        )
        assert (
            normalize_inline_credentials({"host": "h", "extra": {"client_id": "c"}})
            == expected
        )
        assert (
            normalize_inline_credentials({"host": "h", "extra": '{"client_id": "c"}'})
            == expected
        )

    def test_pairs_without_a_string_key_are_skipped(self) -> None:
        pairs: list[dict[str, object]] = [
            {"nokey": "x"},
            {"key": 7, "value": "x"},
            {"key": "host"},
        ]
        assert normalize_inline_credentials(pairs) == {"host": ""}

    def test_empty_inputs_normalize_to_empty(self) -> None:
        assert normalize_inline_credentials(None) == {}
        assert normalize_inline_credentials([]) == {}
        assert normalize_inline_credentials({}) == {}

    def test_malformed_json_extra_raises(self) -> None:
        with pytest.raises(CredentialParseError):
            normalize_inline_credentials({"extra": "{not json"})

    def test_structured_value_raises_naming_the_key(self) -> None:
        with pytest.raises(CredentialParseError) as exc_info:
            normalize_inline_credentials({"scopes": ["a"]})
        assert exc_info.value.credential_name == "scopes"

    def test_conflicting_keys_raise(self) -> None:
        with pytest.raises(CredentialParseError, match="given twice"):
            normalize_inline_credentials({"extra.a": "1", "extra": {"a": "2"}})

    def test_duplicate_pair_keys_raise(self) -> None:
        # The later pair must not silently replace the earlier one.
        with pytest.raises(CredentialParseError, match="'host' is given twice"):
            normalize_inline_credentials(
                [{"key": "host", "value": "old"}, {"key": "host", "value": "new"}]
            )

    def test_parent_and_child_pairs_raise(self) -> None:
        with pytest.raises(CredentialParseError, match="both a value and the parent"):
            normalize_inline_credentials(
                [{"key": "host", "value": "h"}, {"key": "host.name", "value": "n"}]
            )


# ---------------------------------------------------------------------------
# find_prebuilt_credential_ref
# ---------------------------------------------------------------------------


class TestFindPrebuiltCredentialRef:
    def test_app_credential_field_is_found(self) -> None:
        ref = _ref("app")
        assert find_prebuilt_credential_ref(_AppInput(demo_credential=ref)) == ref

    def test_generic_credential_ref_wins(self) -> None:
        class _Both(_AppInput):
            credential_ref: CredentialRef | None = None

        generic = _ref("generic")
        found = find_prebuilt_credential_ref(
            _Both(credential_ref=generic, demo_credential=_ref("app"))
        )
        assert found == generic

    def test_several_app_refs_are_ambiguous(self) -> None:
        class _Two(_AppInput):
            other_credential: CredentialRef | None = None

        two = _Two(demo_credential=_ref("a"), other_credential=_ref("b"))
        with pytest.raises(CredentialRoutingError, match="several credential refs"):
            find_prebuilt_credential_ref(two)

    def test_declared_run_credential_field_picks_one(self) -> None:
        class _Declared(_AppInput):
            run_credential_field: ClassVar[str] = "other_credential"
            other_credential: CredentialRef | None = None

        declared = _Declared(demo_credential=_ref("a"), other_credential=_ref("b"))
        assert find_prebuilt_credential_ref(declared) == _ref("b")
        # Only the declared field is read: an unset one means "no pre-built ref".
        assert (
            find_prebuilt_credential_ref(_Declared(demo_credential=_ref("a"))) is None
        )

    def test_run_credential_field_as_a_model_field_raises(self) -> None:
        # A model field would travel with the payload and let a caller pick the
        # credential; only a ClassVar declaration is honoured.
        class _Misdeclared(_AppInput):
            run_credential_field: str = "demo_credential"

        with pytest.raises(CredentialRoutingError, match="declare it as ClassVar"):
            find_prebuilt_credential_ref(_Misdeclared(demo_credential=_ref("a")))

    def test_nothing_set_returns_none(self) -> None:
        assert find_prebuilt_credential_ref(_AppInput()) is None


# ---------------------------------------------------------------------------
# route_credentials
# ---------------------------------------------------------------------------


class TestRouteCredentials:
    def test_prebuilt_ref_wins_over_guid(self) -> None:
        ref = _ref("app")
        routed = route_credentials(_AppInput(demo_credential=ref, credential_guid="g"))
        assert routed == ResolvedCredentials(ref, {})

    def test_guid_routes_direct(self) -> None:
        ref, inline = route_credentials(_AppInput(credential_guid="g"))
        assert ref is not None and ref.credential_guid == "g"
        assert inline == {}

    def test_populated_agent_spec_routes_agent(self) -> None:
        ref, _ = route_credentials(
            _AppInput(extraction_method="agent", agent_json=_AGENT_SPEC)
        )
        assert ref is not None and ref.agent_spec == _AGENT_SPEC

    def test_miner_extraction_method_routes_by_guid(self) -> None:
        ref, _ = route_credentials(
            _AppInput(extraction_method="query_history", credential_guid="g")
        )
        assert ref is not None and ref.credential_guid == "g"

    @pytest.mark.parametrize("method", ["direct", "query_history", "s3", " S3 "])
    def test_guid_routed_methods(self, method: str) -> None:
        ref, _ = route_credentials(
            _AppInput(extraction_method=method, credential_guid="g")
        )
        assert ref is not None and ref.credential_guid == "g"

    def test_unclassified_extraction_method_raises(self) -> None:
        # Not guessed to be direct: a misspelled or unsupported mode is refused.
        with pytest.raises(CredentialRoutingError):
            route_credentials(_AppInput(extraction_method="drect", credential_guid="g"))

    def test_misrouted_agent_run_raises_instead_of_falling_back(self) -> None:
        # extraction_method=agent with an empty spec: the GUID must not be used,
        # and neither may the inline credentials.
        misrouted = _AppInput(
            extraction_method="agent",
            credential_guid="g",
            credentials=[{"key": "host", "value": "h"}],
        )
        with pytest.raises(CredentialRoutingError):
            route_credentials(misrouted)

    def test_agent_mode_with_empty_spec_and_no_guid_raises(self) -> None:
        # Agent mode alone names a credential route; an empty spec must be
        # refused, not answered with the inline credentials (or nothing).
        for credentials in ([{"key": "host", "value": "h"}], []):
            with pytest.raises(CredentialRoutingError):
                route_credentials(
                    _AppInput(extraction_method="agent", credentials=credentials)
                )

    def test_inline_used_only_without_routing_fields(self) -> None:
        routed = route_credentials(
            _AppInput(credentials=[{"key": "extra.client_id", "value": "c"}])
        )
        assert routed == ResolvedCredentials(None, {"extra.client_id": "c"})

    def test_non_resolvable_input_with_guid_gets_a_guid_ref(self) -> None:
        ref, _ = route_credentials(_SourceLessInput(credential_guid="g"))
        assert ref is not None and ref.credential_guid == "g"

    def test_non_resolvable_input_falls_back_to_inline(self) -> None:
        routed = route_credentials(
            _SourceLessInput(credentials=[{"key": "host", "value": "h"}])
        )
        assert routed == ResolvedCredentials(None, {"host": "h"})

    def test_non_resolvable_input_with_only_an_agent_spec_raises(self) -> None:
        class _AgentOnly(BaseModel):
            agent_json: AgentCredentialSpec | None = None

        with pytest.raises(CredentialResolvableTypeError):
            route_credentials(_AgentOnly(agent_json=_AGENT_SPEC))

    def test_no_credential_at_all(self) -> None:
        assert route_credentials(_AppInput()) == ResolvedCredentials(None, {})

    def test_sdk_extraction_input_routes(self) -> None:
        ref, _ = route_credentials(ExtractionInput(credential_guid="g"))
        assert ref is not None and ref.credential_guid == "g"

    def test_custom_inline_field(self) -> None:
        class _Custom(BaseModel):
            creds: InlineCredentials = Field(default_factory=list)

        routed = route_credentials(
            _Custom(creds=[{"key": "host", "value": "h"}]), inline_field="creds"
        )
        assert routed.inline == {"host": "h"}

    def test_inline_output_fits_the_task_contract(self) -> None:
        _, inline = route_credentials(
            _AppInput(credentials={"host": "h", "extra": '{"client_id": "c"}'})  # type: ignore[arg-type]
        )
        assert _TaskInput(inline_credentials=inline).inline_credentials == inline


# ---------------------------------------------------------------------------
# AppContext.resolve_credential_raw_or_inline
# ---------------------------------------------------------------------------


class TestResolveCredentialRawOrInline:
    async def test_ref_path_resolves_through_the_store(self) -> None:
        store = MockCredentialStore()
        ref = store.add_basic("svc", username="u", password="p")
        ctx = AppContext(
            app_name="a", app_version="1", _secret_store=store.secret_store
        )
        raw = await ctx.resolve_credential_raw_or_inline(ref, {"host": "ignored"})
        assert raw.get("username") == "u"

    async def test_inline_path_returns_the_nested_shape(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        raw = await ctx.resolve_credential_raw_or_inline(
            None, {"host": "h", "extra.client_id": "c"}
        )
        assert raw == {"host": "h", "extra": {"client_id": "c"}}

    async def test_neither_raises(self) -> None:
        ctx = AppContext(app_name="a", app_version="1")
        with pytest.raises(CredentialRoutingError, match="neither"):
            await ctx.resolve_credential_raw_or_inline(None, {})


# ---------------------------------------------------------------------------
# Preflight gate agrees with the tasks on the pre-built ref
# ---------------------------------------------------------------------------


class TestGatePrebuiltRef:
    def test_gate_carries_the_app_credential_field(self) -> None:
        ref = _ref("app")
        gate = PreflightGateInput.from_extraction_input(
            _AppInput(demo_credential=ref), "extract"
        )
        assert gate.credential_ref == ref

    def test_gate_honours_a_declared_run_credential_field(self) -> None:
        class _Declared(_AppInput):
            run_credential_field: ClassVar[str] = "other_credential"
            other_credential: CredentialRef | None = None

        gate = PreflightGateInput.from_extraction_input(
            _Declared(demo_credential=_ref("a"), other_credential=_ref("b")), "extract"
        )
        # The same ref route_credentials hands the tasks.
        assert gate.credential_ref == _ref("b")

    def test_ambiguous_refs_fall_back_to_credential_ref_only(self) -> None:
        class _Two(_AppInput):
            other_credential: CredentialRef | None = None

        gate = PreflightGateInput.from_extraction_input(
            _Two(demo_credential=_ref("a"), other_credential=_ref("b")), "extract"
        )
        assert gate.credential_ref is None


# ---------------------------------------------------------------------------
# FND-6133: one input, one answer from every credential reader
# ---------------------------------------------------------------------------

# A name-only spec: the AE's marketplace placeholder, which is not populated.
_AE_PLACEHOLDER = AgentCredentialSpec.model_validate({"agent-name": "agent-name"})

_MISROUTED_SHAPES = [
    pytest.param(
        {"extraction_method": "agent", "credential_guid": "g-1"},
        id="agent-mode-no-spec",
    ),
    pytest.param(
        {"extraction_method": "dirct", "credential_guid": "g-1"},
        id="misspelt-method",
    ),
    pytest.param(
        {"extraction_method": "agent", "agent_json": {}, "credential_guid": "g-1"},
        id="agent-mode-empty-spec",
    ),
    pytest.param(
        {
            "extraction_method": "agent",
            "agent_json": _AE_PLACEHOLDER,
            "credential_guid": "g-1",
        },
        id="agent-mode-ae-placeholder",
    ),
]


def _gate_reader(inp: ExtractionInput) -> CredentialRef | None:
    """The ref the gate's single-triple path resolves, before the vault call."""
    gate_input = PreflightGateInput.from_extraction_input(inp, "extract")
    assert not gate_input.credential_ref_fields
    return CredentialRef.resolve_or_none(gate_input)


def _sql_app_reader(inp: ExtractionInput) -> CredentialRef | None:
    from application_sdk.templates.sql_app import SqlApp

    return SqlApp().resolve_credential_ref(inp)


def _route_credentials_reader(inp: ExtractionInput) -> CredentialRef | None:
    return route_credentials(inp).ref


_READERS = [
    pytest.param(_gate_reader, id="preflight-gate"),
    pytest.param(_sql_app_reader, id="SqlApp.resolve_credential_ref"),
    pytest.param(_route_credentials_reader, id="route_credentials"),
]


class TestEveryReaderRoutesOneInputTheSameWay:
    """The gate, ``SqlApp`` and ``route_credentials`` share one strict reader.

    Before FND-6133 the gate and ``SqlApp`` used a lenient reader that sent a
    misrouted run to the vault GUID with a WARNING, while ``route_credentials``
    refused it: the gate reported READY on the vault credential and the first
    task failed, or an agent run was extracted with the vault credential.
    """

    @pytest.mark.parametrize("fields", _MISROUTED_SHAPES)
    @pytest.mark.parametrize("reader", _READERS)
    def test_a_misrouted_input_is_refused(self, reader, fields) -> None:
        with pytest.raises(CredentialRoutingError):
            reader(ExtractionInput(**fields))

    @pytest.mark.parametrize("reader", _READERS)
    def test_a_direct_input_routes_its_guid(self, reader) -> None:
        # Control: the GUID route still resolves, and the AE placeholder that
        # rides along on direct runs is ignored.
        inp = ExtractionInput(
            extraction_method="direct",
            agent_json=_AE_PLACEHOLDER,
            credential_guid="g-1",
        )
        assert reader(inp) == CredentialRef(
            name="g-1", credential_type="unknown", credential_guid="g-1"
        )

    @pytest.mark.parametrize("reader", _READERS)
    def test_an_agent_input_routes_its_spec(self, reader) -> None:
        inp = ExtractionInput(
            extraction_method="agent", agent_json=_AGENT_SPEC, credential_guid="g-1"
        )
        ref = reader(inp)
        assert ref is not None and ref.agent_spec == _AGENT_SPEC
        assert ref.credential_guid == ""

    @pytest.mark.parametrize("fields", _MISROUTED_SHAPES)
    async def test_the_gate_source_refuses_before_the_vault(self, fields) -> None:
        # The real GateCredentialSource: the refusal comes before any
        # secret-store lookup.
        from unittest import mock

        from application_sdk.execution._temporal.preflight_gate import (
            GateCredentialSource,
        )

        gate_input = PreflightGateInput.from_extraction_input(
            ExtractionInput(**fields), "extract"
        )
        with mock.patch(
            "application_sdk.execution._temporal.preflight_gate.CredentialResolver"
        ) as resolver:
            with pytest.raises(CredentialRoutingError):
                await GateCredentialSource(gate_input).resolve()
        resolver.assert_not_called()
