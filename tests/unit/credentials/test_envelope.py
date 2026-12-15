"""Tests for the sealed SDR agent configuration (``agent-json-envelope``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from application_sdk.contracts.events import WorkerStartEventData
from application_sdk.credentials.envelope import (
    ENVELOPE_ALG,
    ENVELOPE_KEY,
    KEY_SEED_ENV,
    AgentKeyPair,
    derive_key_pair,
    is_sealed,
    open_agent_spec,
    open_envelope,
    seal,
    token_refresh_key_fields,
    worker_key_pair,
    worker_public_key_advert,
)
from application_sdk.credentials.errors import CredentialParseError
from application_sdk.credentials.spec import AgentCredentialSpec
from tests.unit.credentials._agent_support import (  # noqa: F401
    CLOUDSQL_POSTGRES_AGENT_JSON,
    _bundle,
    _no_bundle_fetch_retry,
    _store_with,
)

_VECTORS = json.loads(
    (Path(__file__).parent / "data" / "agent_json_envelope_vectors.json").read_text()
)["vectors"]

_SECRET = "unit-test-client-secret"
_CLIENT_ID = "oauth-client-unit-test"


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch) -> AgentKeyPair:
    """A worker holding an OAuth client secret, and the pair it derives."""
    monkeypatch.delenv(KEY_SEED_ENV, raising=False)
    monkeypatch.setenv("ATLAN_AUTH_CLIENT_ID", _CLIENT_ID)
    monkeypatch.setenv("ATLAN_AUTH_CLIENT_SECRET", _SECRET)
    return derive_key_pair(_SECRET, client_id=_CLIENT_ID)


def _sealed_agent_json(
    pair: AgentKeyPair, spec: dict[str, Any] | str, *, agent_name: str | None = None
) -> dict[str, Any]:
    """``agent_json`` as Atlan sends it to a worker that reported *pair*."""
    plain = spec if isinstance(spec, str) else json.dumps(spec)
    name = agent_name or json.loads(plain)["agent-name"]
    advert = pair.advert()
    return {
        "agent-name": name,
        "agent-type": "new-app-framework",
        ENVELOPE_KEY: seal(
            plain, public_key=advert["pub"], kid=advert["kid"], agent_name=name
        ),
    }


class TestVectors:
    """The format other implementations (Heracles, AE) are tested against."""

    @pytest.mark.parametrize("vector", _VECTORS, ids=lambda v: v["name"])
    def test_key_pair_matches(self, vector: dict[str, Any]) -> None:
        pair = derive_key_pair(vector["secret"], client_id=vector["client_id"])
        assert pair.advert()["pub"] == vector["expected_public_key"]
        assert pair.kid == vector["expected_kid"]

    @pytest.mark.parametrize("vector", _VECTORS, ids=lambda v: v["name"])
    def test_seal_matches(self, vector: dict[str, Any]) -> None:
        envelope = seal(
            vector["plaintext"],
            public_key=vector["expected_public_key"],
            kid=vector["expected_kid"],
            agent_name=vector["agent_name"],
            _ephemeral_private=bytes.fromhex(vector["ephemeral_private_hex"]),
            _iv=bytes.fromhex(vector["iv_hex"]),
        )
        assert envelope == vector["expected_envelope"]

    @pytest.mark.parametrize("vector", _VECTORS, ids=lambda v: v["name"])
    def test_open_matches(self, vector: dict[str, Any]) -> None:
        pair = derive_key_pair(vector["secret"], client_id=vector["client_id"])
        opened = open_envelope(
            vector["expected_envelope"],
            agent_name=vector["agent_name"],
            key_pair=pair,
        )
        assert opened.decode() == vector["plaintext"]


class TestSealAndOpen:
    def test_round_trip_uses_a_fresh_ephemeral_key_each_time(self) -> None:
        pair = derive_key_pair(_SECRET, client_id=_CLIENT_ID)
        advert = pair.advert()
        first = seal("{}", public_key=advert["pub"], kid=pair.kid, agent_name="a")
        second = seal("{}", public_key=advert["pub"], kid=pair.kid, agent_name="a")
        assert first["epk"] != second["epk"]
        assert first["ct"] != second["ct"]
        assert open_envelope(first, agent_name="a", key_pair=pair) == b"{}"

    def test_derivation_is_deterministic_and_bound_to_client_id(self) -> None:
        assert derive_key_pair(_SECRET, client_id="a") == derive_key_pair(
            _SECRET, client_id="a"
        )
        assert derive_key_pair(_SECRET, client_id="a").kid != (
            derive_key_pair(_SECRET, client_id="b").kid
        )

    def test_empty_secret_is_refused(self) -> None:
        with pytest.raises(ValueError, match="empty secret"):
            derive_key_pair("")

    def test_seal_refuses_a_kid_that_does_not_match_the_key(self) -> None:
        pair = derive_key_pair(_SECRET)
        with pytest.raises(ValueError, match="kid does not match"):
            seal("{}", public_key=pair.advert()["pub"], kid="wrong", agent_name="a")

    def test_another_workers_key_cannot_open_it(self) -> None:
        mine = derive_key_pair(_SECRET)
        other = derive_key_pair("another-secret")
        envelope = seal(
            "{}", public_key=mine.advert()["pub"], kid=mine.kid, agent_name="a"
        )
        with pytest.raises(CredentialParseError, match="run it again"):
            open_envelope(envelope, agent_name="a", key_pair=other)

    def test_moving_it_to_another_agent_fails_authentication(self) -> None:
        pair = derive_key_pair(_SECRET)
        envelope = seal(
            "{}", public_key=pair.advert()["pub"], kid=pair.kid, agent_name="a"
        )
        with pytest.raises(CredentialParseError, match="could not be decrypted"):
            open_envelope(envelope, agent_name="b", key_pair=pair)

    def test_tampering_fails_authentication(self) -> None:
        pair = derive_key_pair(_SECRET)
        envelope = seal(
            "{}", public_key=pair.advert()["pub"], kid=pair.kid, agent_name="a"
        )
        flipped = "A" if envelope["ct"][0] != "A" else "B"
        tampered = {**envelope, "ct": flipped + envelope["ct"][1:]}
        with pytest.raises(CredentialParseError, match="could not be decrypted"):
            open_envelope(tampered, agent_name="a", key_pair=pair)

    @pytest.mark.parametrize(
        "change",
        [{"v": 2}, {"alg": "RSA-OAEP"}, {"ct": 7}, {"kid": None}],
        ids=["version", "alg", "ct-type", "kid-missing"],
    )
    def test_unsupported_or_malformed_envelope(self, change: dict[str, Any]) -> None:
        pair = derive_key_pair(_SECRET)
        envelope = {
            **seal("{}", public_key=pair.advert()["pub"], kid=pair.kid, agent_name="a"),
            **change,
        }
        with pytest.raises(CredentialParseError):
            open_envelope(envelope, agent_name="a", key_pair=pair)


class TestWorkerKey:
    def test_no_secret_means_no_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (KEY_SEED_ENV, "ATLAN_AUTH_CLIENT_SECRET"):
            monkeypatch.delenv(name, raising=False)
        assert worker_key_pair() is None
        assert worker_public_key_advert() is None

    def test_client_secret_gives_the_derived_pair(
        self, worker_env: AgentKeyPair
    ) -> None:
        assert worker_key_pair() == worker_env
        assert worker_public_key_advert() == {
            "v": 1,
            "alg": ENVELOPE_ALG,
            "kid": worker_env.kid,
            "pub": worker_env.advert()["pub"],
        }

    def test_seed_replaces_the_client_secret(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(KEY_SEED_ENV, "customer-seed")
        pair = worker_key_pair()
        assert pair == derive_key_pair("customer-seed", client_id=_CLIENT_ID)
        assert pair != worker_env


class TestTokenRefreshKeyFields:
    """token_refresh repeats the key so event-ingress can heal a lost worker_start."""

    def test_flat_strings_of_this_workers_key(self, worker_env: AgentKeyPair) -> None:
        assert token_refresh_key_fields() == {
            "agent_json_key_alg": ENVELOPE_ALG,
            "agent_json_key_kid": worker_env.kid,
            "agent_json_key_pub": worker_env.advert()["pub"],
        }

    def test_all_empty_without_a_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (KEY_SEED_ENV, "ATLAN_AUTH_CLIENT_SECRET"):
            monkeypatch.delenv(name, raising=False)
        assert token_refresh_key_fields() == {
            "agent_json_key_alg": "",
            "agent_json_key_kid": "",
            "agent_json_key_pub": "",
        }


class TestSpec:
    def test_sealed_spec_is_populated_with_only_routing_keys(
        self, worker_env: AgentKeyPair
    ) -> None:
        agent_json = _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        spec = AgentCredentialSpec.model_validate(agent_json)
        assert spec.sealed == agent_json[ENVELOPE_KEY]
        assert spec.agent_name == "cloudsql-postgres-agent"
        assert spec.secret_path == ""
        assert spec.is_populated()
        assert is_sealed(agent_json)

    def test_sealed_spec_parses_from_a_json_string(
        self, worker_env: AgentKeyPair
    ) -> None:
        agent_json = json.dumps(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        assert AgentCredentialSpec.model_validate(agent_json).sealed is not None

    def test_plain_spec_is_not_sealed(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert spec.sealed is None
        assert not is_sealed(json.loads(CLOUDSQL_POSTGRES_AGENT_JSON))

    def test_serialised_form_keeps_only_ciphertext(
        self, worker_env: AgentKeyPair
    ) -> None:
        agent_json = _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        dumped = json.dumps(
            AgentCredentialSpec.model_validate(agent_json).model_dump(by_alias=True)
        )
        assert "atlan/dev/cloudsql" not in dumped
        assert "34.122.182.89" not in dumped


class TestOpenAgentSpec:
    def test_plain_spec_is_returned_as_is(self) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert open_agent_spec(spec) is spec

    def test_sealed_spec_opens_to_the_original(self, worker_env: AgentKeyPair) -> None:
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        opened = open_agent_spec(sealed)
        assert opened == AgentCredentialSpec.model_validate(
            CLOUDSQL_POSTGRES_AGENT_JSON
        )
        assert opened.sealed is None

    def test_opens_into_the_apps_own_spec_type(self, worker_env: AgentKeyPair) -> None:
        class AppSpec(AgentCredentialSpec):
            pass

        sealed = AppSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        assert type(open_agent_spec(sealed)) is AppSpec

    def test_worker_without_a_key_refuses(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        monkeypatch.delenv("ATLAN_AUTH_CLIENT_SECRET")
        with pytest.raises(CredentialParseError, match="no key"):
            open_agent_spec(sealed)

    def test_another_agents_config_is_refused(self, worker_env: AgentKeyPair) -> None:
        other = json.loads(CLOUDSQL_POSTGRES_AGENT_JSON) | {"agent-name": "other"}
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, other, agent_name="cloudsql-postgres-agent")
        )
        with pytest.raises(CredentialParseError, match="different agent"):
            open_agent_spec(sealed)

    def test_an_envelope_inside_an_envelope_is_refused(
        self, worker_env: AgentKeyPair
    ) -> None:
        inner = _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, inner, agent_name="cloudsql-postgres-agent")
        )
        with pytest.raises(CredentialParseError, match="another envelope"):
            open_agent_spec(sealed)


class TestResolution:
    """A sealed config routes like a plain one and opens only at resolution."""

    async def test_sealed_config_resolves_like_the_plain_one(
        self, worker_env: AgentKeyPair
    ) -> None:
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver
        from application_sdk.templates.contracts.sql_metadata import ExtractionInput

        store = _store_with(
            **{
                "atlan/dev/cloudsql": _bundle(
                    username="real_pg_user",
                    password="real_pg_password",
                    database="real_pg_db",
                )
            }
        )
        resolver = CredentialResolver(store)

        def ref_for(agent_json: Any) -> CredentialRef:
            # Workflow code: the typed input validates and routes the field
            # without opening it.
            return CredentialRef.resolve(
                ExtractionInput.model_validate(
                    {"extraction_method": "agent", "agent_json": agent_json}
                )
            )

        plain = await resolver.resolve_raw(ref_for(CLOUDSQL_POSTGRES_AGENT_JSON))
        ref = ref_for(_sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON))
        assert ref.agent_spec is not None and ref.agent_spec.sealed is not None

        assert await resolver.resolve_raw(ref) == plain
        assert plain["password"] == "real_pg_password"


class TestEvents:
    def test_worker_start_carries_the_public_key_only_when_present(self) -> None:
        start = WorkerStartEventData(
            application_name="app",
            deployment_name="d",
            task_queue="q",
            namespace="default",
            host="h",
            port="7233",
            connection_string="h:7233",
            max_concurrent_activities=None,
            workflow_count=1,
            activity_count=1,
        )
        # A worker without a key sends the payload it sent before.
        assert start.agent_json_public_key is None
        assert "agent_json_public_key" not in start.model_dump()
        advert = derive_key_pair(_SECRET).advert()
        keyed = WorkerStartEventData.model_validate(
            start.model_dump() | {"agent_json_public_key": advert}
        )
        assert keyed.model_dump()["agent_json_public_key"] == advert
