"""Tests for the sealed SDR agent configuration (``agent-json-envelope``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from application_sdk.contracts.events import WorkerStartEventData
from application_sdk.credentials.envelope import (
    ENVELOPE_ALG,
    ENVELOPE_ALG_V2,
    ENVELOPE_KEY,
    KEY_SEED_ENV,
    PLAINTEXT_RECEIVED_METRIC,
    PREVIOUS_KEY_SEED_ENV,
    AgentKeyPair,
    derive_key_pair,
    is_sealed,
    kem_key_id,
    open_agent_spec,
    open_envelope,
    seal,
    seal_v2,
    token_refresh_key_fields,
    worker_key_pair,
    worker_key_ring,
    worker_public_key_advert,
)
from application_sdk.credentials.errors import (
    AgentJsonKeyMismatchError,
    CredentialError,
    CredentialParseError,
    CredentialRoutingError,
)
from application_sdk.credentials.spec import AgentCredentialSpec
from tests.unit.credentials._agent_support import (  # noqa: F401
    CLOUDSQL_POSTGRES_AGENT_JSON,
    _bundle,
    _no_bundle_fetch_retry,
    _store_with,
)

_VECTOR_FILE = json.loads(
    (Path(__file__).parent / "data" / "agent_json_envelope_vectors.json").read_text()
)
_VECTORS = _VECTOR_FILE["vectors"]
_V2_VECTORS = _VECTOR_FILE["v2_vectors"]

_SECRET = "unit-test-client-secret"
_CLIENT_ID = "oauth-client-unit-test"


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch) -> AgentKeyPair:
    """A worker holding an OAuth client secret, and the pair it derives."""
    monkeypatch.delenv(KEY_SEED_ENV, raising=False)
    monkeypatch.delenv(PREVIOUS_KEY_SEED_ENV, raising=False)
    monkeypatch.setenv("ATLAN_AUTH_CLIENT_ID", _CLIENT_ID)
    monkeypatch.setenv("ATLAN_AUTH_CLIENT_SECRET", _SECRET)
    # Only an SDR agent reports a key; the hosted case is TestHostedWorker.
    monkeypatch.setattr(
        "application_sdk.credentials.envelope._is_sdr_agent", lambda: True
    )
    return derive_key_pair(_SECRET, client_id=_CLIENT_ID)


def _sealed_agent_json(
    pair: AgentKeyPair,
    spec: dict[str, Any] | str,
    *,
    agent_name: str | None = None,
    v2: bool = False,
) -> dict[str, Any]:
    """``agent_json`` as Atlan sends it to a worker that reported *pair*."""
    plain = spec if isinstance(spec, str) else json.dumps(spec)
    name = agent_name or json.loads(plain)["agent-name"]
    advert = pair.advert()
    envelope = (
        seal_v2(
            plain,
            public_key=advert["pub"],
            kem_public_key=advert["kem_pub"],
            kem_kid=advert["kem_kid"],
            agent_name=name,
        )
        if v2
        else seal(plain, public_key=advert["pub"], kid=advert["kid"], agent_name=name)
    )
    return {
        "agent-name": name,
        "agent-type": "new-app-framework",
        ENVELOPE_KEY: envelope,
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


class TestV2Vectors:
    """The v2 (hybrid X25519 + ML-KEM-768) format, pinned for Heracles and AE.

    ML-KEM encapsulation randomness cannot be fixed, so the vectors pin the key
    derivation and an envelope sealed once, which every implementation opens.
    """

    @pytest.mark.parametrize("vector", _V2_VECTORS, ids=lambda v: v["name"])
    def test_keys_match(self, vector: dict[str, Any]) -> None:
        pair = derive_key_pair(vector["secret"], client_id=vector["client_id"])
        advert = pair.advert()
        assert advert["pub"] == vector["expected_public_key"]
        assert pair.kid == vector["expected_kid"]
        assert pair.kem_seed.hex() == vector["expected_kem_seed_hex"]
        assert advert["kem_pub"] == vector["expected_kem_public_key"]
        assert pair.kem_kid == vector["expected_kem_kid"]
        assert len(pair.kem_public_raw) == 1184
        assert kem_key_id(pair.public_raw, pair.kem_public_raw) == pair.kem_kid

    @pytest.mark.parametrize("vector", _V2_VECTORS, ids=lambda v: v["name"])
    def test_open_matches(self, vector: dict[str, Any]) -> None:
        pair = derive_key_pair(vector["secret"], client_id=vector["client_id"])
        opened = open_envelope(
            vector["envelope"], agent_name=vector["agent_name"], key_pair=pair
        )
        assert opened.decode() == vector["plaintext"]

    @pytest.mark.parametrize("vector", _V2_VECTORS, ids=lambda v: v["name"])
    def test_fixed_ephemeral_and_nonce_reproduce_epk_and_iv(
        self, vector: dict[str, Any]
    ) -> None:
        envelope = seal_v2(
            vector["plaintext"],
            public_key=vector["expected_public_key"],
            kem_public_key=vector["expected_kem_public_key"],
            kem_kid=vector["expected_kem_kid"],
            agent_name=vector["agent_name"],
            _ephemeral_private=bytes.fromhex(vector["ephemeral_private_hex"]),
            _iv=bytes.fromhex(vector["iv_hex"]),
        )
        pinned = vector["envelope"]
        assert {k: envelope[k] for k in ("v", "alg", "kid", "epk", "iv")} == {
            k: pinned[k] for k in ("v", "alg", "kid", "epk", "iv")
        }
        assert set(envelope) == set(pinned)

    @pytest.mark.parametrize("field", ["kem_ct", "ct", "epk"])
    def test_vector_envelope_tampered_does_not_open(self, field: str) -> None:
        vector = _V2_VECTORS[0]
        pair = derive_key_pair(vector["secret"], client_id=vector["client_id"])
        value = vector["envelope"][field]
        flipped = ("A" if value[5] != "A" else "B").join((value[:5], value[6:]))
        with pytest.raises(CredentialParseError) as excinfo:
            open_envelope(
                {**vector["envelope"], field: flipped},
                agent_name=vector["agent_name"],
                key_pair=pair,
            )
        assert excinfo.value.effective_retryable is False

    def test_vector_envelope_under_another_agent_does_not_open(self) -> None:
        vector = _V2_VECTORS[0]
        pair = derive_key_pair(vector["secret"], client_id=vector["client_id"])
        with pytest.raises(CredentialParseError, match="could not be decrypted"):
            open_envelope(vector["envelope"], agent_name="other", key_pair=pair)

    def test_v1_and_v2_share_the_x25519_key(self) -> None:
        by_secret = {v["secret"]: v for v in _VECTORS}
        for vector in _V2_VECTORS:
            assert by_secret[vector["secret"]]["expected_kid"] == vector["expected_kid"]


class TestSealAndOpenV2:
    def test_round_trip(self) -> None:
        pair = derive_key_pair(_SECRET, client_id=_CLIENT_ID)
        advert = pair.advert()
        envelope = seal_v2(
            '{"a": 1}',
            public_key=advert["pub"],
            kem_public_key=advert["kem_pub"],
            kem_kid=pair.kem_kid,
            agent_name="a",
        )
        assert envelope["v"] == 2
        assert envelope["alg"] == ENVELOPE_ALG_V2
        assert envelope["kid"] == pair.kem_kid
        assert set(envelope) == {"v", "alg", "kid", "epk", "kem_ct", "iv", "ct"}
        assert open_envelope(envelope, agent_name="a", key_pair=pair) == b'{"a": 1}'

    def test_seal_refuses_a_kem_kid_that_does_not_match(self) -> None:
        pair = derive_key_pair(_SECRET)
        advert = pair.advert()
        with pytest.raises(ValueError, match="kem_kid does not match"):
            seal_v2(
                "{}",
                public_key=advert["pub"],
                kem_public_key=advert["kem_pub"],
                kem_kid=pair.kid,
                agent_name="a",
            )

    def test_another_workers_key_is_a_retryable_mismatch(self) -> None:
        mine = derive_key_pair(_SECRET)
        other = derive_key_pair("another-secret")
        envelope = _sealed_agent_json(mine, '{"agent-name": "a"}', v2=True)[
            ENVELOPE_KEY
        ]
        with pytest.raises(AgentJsonKeyMismatchError) as excinfo:
            open_envelope(envelope, agent_name="a", key_pair=other)
        assert excinfo.value.effective_retryable is True

    def test_missing_kem_ct_is_malformed(self) -> None:
        pair = derive_key_pair(_SECRET)
        envelope = _sealed_agent_json(pair, '{"agent-name": "a"}', v2=True)[
            ENVELOPE_KEY
        ]
        envelope.pop("kem_ct")
        with pytest.raises(CredentialParseError):
            open_envelope(envelope, agent_name="a", key_pair=pair)

    def test_short_kem_ct_is_malformed_not_a_crash(self) -> None:
        pair = derive_key_pair(_SECRET)
        envelope = _sealed_agent_json(pair, '{"agent-name": "a"}', v2=True)[
            ENVELOPE_KEY
        ]
        with pytest.raises(CredentialParseError, match="could not be decrypted"):
            open_envelope(
                {**envelope, "kem_ct": envelope["kem_ct"][:40]},
                agent_name="a",
                key_pair=pair,
            )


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
        with pytest.raises(AgentJsonKeyMismatchError, match="run it again") as excinfo:
            open_envelope(envelope, agent_name="a", key_pair=other)
        # Retryable (another replica may hold the key), and still a credential
        # error for existing except blocks; a damaged envelope is neither.
        assert excinfo.value.effective_retryable is True
        assert isinstance(excinfo.value, CredentialError)
        assert not isinstance(excinfo.value, CredentialParseError)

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
        with pytest.raises(
            CredentialParseError, match="could not be decrypted"
        ) as excinfo:
            open_envelope(tampered, agent_name="a", key_pair=pair)
        assert excinfo.value.effective_retryable is False

    @pytest.mark.parametrize(
        "change",
        [
            {"v": 2},
            {"v": 3},
            {"alg": "RSA-OAEP"},
            {"ct": 7},
            {"kid": None},
            {"kid": ""},
            {"kid": "not/a+key+id!!!!"},
        ],
        ids=[
            "v2-with-v1-alg",
            "version",
            "alg",
            "ct-type",
            "kid-missing",
            "kid-empty",
            "kid-format",
        ],
    )
    def test_unsupported_or_malformed_envelope(self, change: dict[str, Any]) -> None:
        pair = derive_key_pair(_SECRET)
        envelope = {
            **seal("{}", public_key=pair.advert()["pub"], kid=pair.kid, agent_name="a"),
            **change,
        }
        with pytest.raises(CredentialParseError) as excinfo:
            open_envelope(envelope, agent_name="a", key_pair=pair)
        assert excinfo.value.effective_retryable is False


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
        advert = worker_public_key_advert()
        assert advert is not None
        since = advert.pop("since")
        assert since.isdigit()
        assert advert == {
            "v": 2,
            "alg": ENVELOPE_ALG_V2,
            "kid": worker_env.kid,
            "pub": worker_env.advert()["pub"],
            "kem_kid": worker_env.kem_kid,
            "kem_pub": worker_env.advert()["kem_pub"],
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
        fields = token_refresh_key_fields()
        assert fields.pop("agent_json_key_since").isdigit()
        assert fields == {
            # The v1 suite: released senders check it.
            "agent_json_key_alg": ENVELOPE_ALG,
            "agent_json_key_kid": worker_env.kid,
            "agent_json_key_pub": worker_env.advert()["pub"],
            "agent_json_key_kem_kid": worker_env.kem_kid,
            "agent_json_key_kem_pub": worker_env.advert()["kem_pub"],
        }

    def test_since_matches_the_worker_start_advert(
        self, worker_env: AgentKeyPair
    ) -> None:
        advert = worker_public_key_advert()
        assert advert is not None
        assert token_refresh_key_fields()["agent_json_key_since"] == advert["since"]

    def test_all_empty_without_a_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (KEY_SEED_ENV, "ATLAN_AUTH_CLIENT_SECRET"):
            monkeypatch.delenv(name, raising=False)
        assert token_refresh_key_fields() == {
            "agent_json_key_alg": "",
            "agent_json_key_kid": "",
            "agent_json_key_pub": "",
            "agent_json_key_kem_kid": "",
            "agent_json_key_kem_pub": "",
            "agent_json_key_since": "",
        }


class TestHostedWorker:
    """A hosted worker holds the client secret too, but reports no key."""

    @pytest.fixture
    def hosted(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> AgentKeyPair:
        monkeypatch.setattr(
            "application_sdk.credentials.envelope._is_sdr_agent", lambda: False
        )
        return worker_env

    def test_no_advert_and_empty_refresh_fields(self, hosted: AgentKeyPair) -> None:
        assert worker_public_key_advert() is None
        assert set(token_refresh_key_fields().values()) == {""}

    def test_plaintext_is_not_flagged(self, hosted: AgentKeyPair) -> None:
        from unittest import mock

        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        with mock.patch("application_sdk.credentials.envelope.logger") as log:
            assert open_agent_spec(spec) is spec
        log.warning.assert_not_called()

    def test_is_sdr_agent_follows_the_sdk_gate(self) -> None:
        from unittest import mock

        from application_sdk.credentials import envelope

        with mock.patch(
            "application_sdk.credentials.envelope.is_sdr_worker", return_value=False
        ):
            assert envelope._is_sdr_agent() is False
        with mock.patch(
            "application_sdk.credentials.envelope.is_sdr_worker", return_value=True
        ):
            assert envelope._is_sdr_agent() is True


class TestDerivationFailure:
    """A worker that cannot derive its key reports none instead of failing."""

    @pytest.mark.parametrize(
        "exc",
        [
            pytest.param(
                __import__(
                    "cryptography.exceptions", fromlist=["UnsupportedAlgorithm"]
                ).UnsupportedAlgorithm("no ML-KEM"),
                id="unsupported-algorithm",
            ),
            pytest.param(ValueError("bad key"), id="value-error"),
        ],
    )
    def test_reports_no_key_and_warns_once(
        self,
        worker_env: AgentKeyPair,
        monkeypatch: pytest.MonkeyPatch,
        exc: Exception,
    ) -> None:
        from unittest import mock

        from application_sdk.credentials import envelope

        monkeypatch.setattr(envelope, "_derivation_failure_logged", False)

        def _boom() -> AgentKeyPair:
            raise exc

        monkeypatch.setattr(envelope, "worker_key_pair", _boom)
        with mock.patch("application_sdk.credentials.envelope.logger") as log:
            assert worker_public_key_advert() is None
            assert set(token_refresh_key_fields().values()) == {""}
        log.warning.assert_called_once()


class TestSpec:
    def test_sealed_spec_is_populated_unopened(self, worker_env: AgentKeyPair) -> None:
        agent_json = _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        spec = AgentCredentialSpec.model_validate(agent_json)
        assert spec.sealed == agent_json[ENVELOPE_KEY]
        assert spec.agent_name == "cloudsql-postgres-agent"
        # Its fields are inside the envelope: only the opened spec has them.
        assert spec.secret_path == ""
        # Apps route on is_populated() in workflow code: a sealed spec must
        # still route to the agent, as its plaintext form did before sealing.
        assert spec.is_populated()
        opened = open_agent_spec(spec)
        assert opened.sealed is None
        assert opened.is_populated()
        assert is_sealed(agent_json)

    def test_app_style_routing_sends_a_sealed_spec_to_the_agent(
        self, worker_env: AgentKeyPair
    ) -> None:
        """The pattern connector apps use in workflow code:
        ``if agent.is_populated(): ref = CredentialRef.resolve(input)``."""
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.templates.contracts.sql_metadata import ExtractionInput

        source = ExtractionInput.model_validate(
            {
                "extraction_method": "agent",
                "agent_json": _sealed_agent_json(
                    worker_env, CLOUDSQL_POSTGRES_AGENT_JSON
                ),
            }
        )
        assert source.agent_json is not None
        assert source.agent_json.is_populated()
        ref = CredentialRef.resolve(source)
        assert ref.agent_spec is not None
        assert ref.agent_spec.sealed is not None

    def test_sealed_placeholder_opens_to_an_unpopulated_spec(
        self, worker_env: AgentKeyPair
    ) -> None:
        spec = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, {"agent-name": "placeholder"})
        )
        # Unopened it cannot be told from a real spec; the opened one decides.
        assert spec.is_populated()
        assert not open_agent_spec(spec).is_populated()

    def test_sealed_spec_without_a_name_is_not_populated(
        self, worker_env: AgentKeyPair
    ) -> None:
        agent_json = _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        agent_json.pop("agent-name")
        assert not AgentCredentialSpec.model_validate(agent_json).is_populated()

    def test_may_be_populated_is_a_deprecated_alias(
        self, worker_env: AgentKeyPair
    ) -> None:
        spec = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        with pytest.warns(DeprecationWarning, match="is_populated"):
            assert spec.may_be_populated() is spec.is_populated()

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

    def test_v2_sealed_spec_opens(self, worker_env: AgentKeyPair) -> None:
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        )
        assert sealed.sealed is not None and sealed.sealed["v"] == 2
        assert open_agent_spec(sealed) == AgentCredentialSpec.model_validate(
            CLOUDSQL_POSTGRES_AGENT_JSON
        )

    def test_opening_an_opened_spec_is_a_no_op(self, worker_env: AgentKeyPair) -> None:
        opened = open_agent_spec(
            AgentCredentialSpec.model_validate(
                _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
            )
        )
        assert open_agent_spec(opened) is opened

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

    async def test_v2_sealed_config_resolves_like_the_plain_one(
        self, worker_env: AgentKeyPair
    ) -> None:
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver

        store = _store_with(
            **{"atlan/dev/cloudsql": _bundle(username="u", password="pw", database="d")}
        )
        resolver = CredentialResolver(store)
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        )
        plain = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert await resolver.resolve_raw(
            CredentialRef(agent_spec=sealed)
        ) == await resolver.resolve_raw(CredentialRef(agent_spec=plain))

    async def test_sealed_placeholder_in_agent_mode_is_refused_like_a_plain_one(
        self, worker_env: AgentKeyPair
    ) -> None:
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver
        from application_sdk.templates.contracts.sql_metadata import ExtractionInput

        placeholder = {"agent-name": "cloudsql-postgres-agent"}
        # Plaintext: refused at routing.
        with pytest.raises(CredentialRoutingError):
            CredentialRef.resolve(
                ExtractionInput.model_validate(
                    {"extraction_method": "agent", "agent_json": placeholder}
                )
            )
        # Sealed: routing cannot tell, so the resolver refuses it once opened.
        ref = CredentialRef.resolve(
            ExtractionInput.model_validate(
                {
                    "extraction_method": "agent",
                    "agent_json": _sealed_agent_json(worker_env, placeholder),
                }
            )
        )
        with pytest.raises(CredentialRoutingError):
            await CredentialResolver(_store_with()).resolve_raw(ref)

    async def test_sealed_placeholder_falls_through_to_the_guid(
        self, worker_env: AgentKeyPair
    ) -> None:
        import warnings
        from unittest import mock

        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver

        sealed = _sealed_agent_json(worker_env, {"agent-name": "a"})
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            ref = CredentialRef.from_workflow_args(
                {
                    "extraction_method": "agent",
                    "agent_json": sealed,
                    "credential_guid": "guid-1",
                }
            )
        resolver = CredentialResolver(_store_with())
        with mock.patch.object(
            resolver, "_resolve_by_guid", mock.AsyncMock(return_value={"k": "v"})
        ) as by_guid:
            assert await resolver.resolve_raw(ref) == {"k": "v"}
        routed = by_guid.await_args.args[0]
        assert routed.agent_spec is None and routed.credential_guid == "guid-1"

    async def test_sealed_placeholder_guid_fallback_resolves_as_raw(
        self, worker_env: AgentKeyPair
    ) -> None:
        import warnings
        from unittest import mock

        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver
        from application_sdk.credentials.types import RawCredential

        sealed = _sealed_agent_json(worker_env, {"agent-name": "a"})
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            ref = CredentialRef.from_workflow_args(
                {
                    "extraction_method": "agent",
                    "agent_json": sealed,
                    "credential_guid": "guid-1",
                }
            )
        resolver = CredentialResolver(_store_with())
        with mock.patch.object(
            resolver, "_resolve_by_guid", mock.AsyncMock(return_value={"k": "v"})
        ):
            credential = await resolver.resolve(ref)
        # The typed path takes the same raw route as a plaintext placeholder.
        assert isinstance(credential, RawCredential)
        assert credential.data == {"k": "v"}

    async def test_sealed_spec_on_a_direct_run_does_not_name_a_credential(
        self, worker_env: AgentKeyPair
    ) -> None:
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.templates.contracts.sql_metadata import ExtractionInput

        # AE replays the name-only placeholder onto direct runs; sealed, it
        # must not make a GUID-less direct run look like it names a credential.
        source = ExtractionInput.model_validate(
            {
                "extraction_method": "direct",
                "agent_json": _sealed_agent_json(worker_env, {"agent-name": "a"}),
            }
        )
        assert CredentialRef.resolve_or_none(source) is None

    async def test_key_mismatch_surfaces_as_retryable(
        self, worker_env: AgentKeyPair
    ) -> None:
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver

        other = derive_key_pair("someone-else", client_id=_CLIENT_ID)
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(other, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        )
        with pytest.raises(AgentJsonKeyMismatchError) as excinfo:
            await CredentialResolver(_store_with()).resolve_raw(
                CredentialRef(agent_spec=sealed)
            )
        assert excinfo.value.effective_retryable is True

    async def test_secret_store_check_opens_defensively(
        self, worker_env: AgentKeyPair
    ) -> None:
        from application_sdk.credentials.agent import check_secret_store_access

        store = _store_with(
            **{"atlan/dev/cloudsql": _bundle(username="u", password="pw", database="d")}
        )
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        plain = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert await check_secret_store_access(
            sealed, store
        ) == await check_secret_store_access(plain, store)


class TestRotation:
    """The previous key keeps in-flight runs opening while a secret rotates."""

    _OLD = "old-client-secret"

    def test_previous_key_opens_runs_sealed_before_the_rotation(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = derive_key_pair(self._OLD, client_id=_CLIENT_ID)
        monkeypatch.setenv(PREVIOUS_KEY_SEED_ENV, self._OLD)
        assert worker_key_ring() == (worker_env, old)
        for v2 in (False, True):
            sealed = AgentCredentialSpec.model_validate(
                _sealed_agent_json(old, CLOUDSQL_POSTGRES_AGENT_JSON, v2=v2)
            )
            assert open_agent_spec(sealed).secret_path == "atlan/dev/cloudsql"
        # The current key still opens too.
        current = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        )
        assert open_agent_spec(current).secret_path == "atlan/dev/cloudsql"

    def test_previous_key_is_never_advertised(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(PREVIOUS_KEY_SEED_ENV, self._OLD)
        advert = worker_public_key_advert()
        assert advert is not None
        assert advert["kid"] == worker_env.kid
        assert advert["kem_kid"] == worker_env.kem_kid
        assert token_refresh_key_fields()["agent_json_key_kid"] == worker_env.kid

    def test_without_the_previous_key_an_old_run_is_a_retryable_mismatch(
        self, worker_env: AgentKeyPair
    ) -> None:
        old = derive_key_pair(self._OLD, client_id=_CLIENT_ID)
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(old, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        )
        with pytest.raises(
            AgentJsonKeyMismatchError, match=PREVIOUS_KEY_SEED_ENV
        ) as excinfo:
            open_agent_spec(sealed)
        assert excinfo.value.effective_retryable is True

    def test_seed_rotation_keeps_the_old_client_secret_as_previous(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Moving from the client secret to a customer seed: the client secret
        # becomes the previous secret.
        monkeypatch.setenv(KEY_SEED_ENV, "customer-seed")
        monkeypatch.setenv(PREVIOUS_KEY_SEED_ENV, _SECRET)
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        assert open_agent_spec(sealed).secret_path == "atlan/dev/cloudsql"

    def test_previous_equal_to_current_adds_nothing(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(PREVIOUS_KEY_SEED_ENV, _SECRET)
        assert worker_key_ring() == (worker_env,)

    def test_tampered_envelope_for_the_previous_key_is_not_retryable(
        self, worker_env: AgentKeyPair, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = derive_key_pair(self._OLD, client_id=_CLIENT_ID)
        monkeypatch.setenv(PREVIOUS_KEY_SEED_ENV, self._OLD)
        agent_json = _sealed_agent_json(old, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        ct = agent_json[ENVELOPE_KEY]["ct"]
        agent_json[ENVELOPE_KEY]["ct"] = ("A" if ct[0] != "A" else "B") + ct[1:]
        with pytest.raises(CredentialParseError) as excinfo:
            open_agent_spec(AgentCredentialSpec.model_validate(agent_json))
        assert excinfo.value.effective_retryable is False


class TestPlaintextReceived:
    """A key-holding worker that gets agent_json in the clear says so."""

    @pytest.fixture
    def metrics(self) -> Any:
        from unittest import mock

        counter = mock.MagicMock()
        meter = mock.MagicMock()
        meter.create_counter.return_value = counter
        with mock.patch(
            "application_sdk.credentials.envelope._otel_metrics.get_meter",
            return_value=meter,
        ):
            yield meter

    @pytest.fixture
    def warnings(self) -> Any:
        from unittest import mock

        with mock.patch("application_sdk.credentials.envelope.logger") as log:
            yield log.warning

    def test_populated_plaintext_is_warned_and_counted(
        self, worker_env: AgentKeyPair, metrics: Any, warnings: Any
    ) -> None:
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert open_agent_spec(spec) is spec
        metrics.create_counter.assert_called_once()
        assert metrics.create_counter.call_args.args[0] == PLAINTEXT_RECEIVED_METRIC
        assert PLAINTEXT_RECEIVED_METRIC == "sdr_agent_json_plaintext_received_total"
        metrics.create_counter.return_value.add.assert_called_once_with(1)
        warnings.assert_called_once()
        # Never the values: only the agent name reaches the log.
        logged = " ".join(str(a) for a in warnings.call_args.args)
        assert "atlan/dev/cloudsql" not in logged
        assert "34.122.182.89" not in logged

    def test_worker_without_a_key_is_silent(
        self, monkeypatch: pytest.MonkeyPatch, metrics: Any, warnings: Any
    ) -> None:
        for name in (KEY_SEED_ENV, "ATLAN_AUTH_CLIENT_SECRET"):
            monkeypatch.delenv(name, raising=False)
        open_agent_spec(
            AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        )
        metrics.create_counter.assert_not_called()
        warnings.assert_not_called()

    def test_placeholder_is_not_counted(
        self, worker_env: AgentKeyPair, metrics: Any, warnings: Any
    ) -> None:
        open_agent_spec(AgentCredentialSpec.model_validate({"agent-name": "a"}))
        metrics.create_counter.assert_not_called()
        warnings.assert_not_called()

    def test_sealed_and_reopened_specs_are_not_counted(
        self, worker_env: AgentKeyPair, metrics: Any, warnings: Any
    ) -> None:
        sealed = AgentCredentialSpec.model_validate(
            _sealed_agent_json(worker_env, CLOUDSQL_POSTGRES_AGENT_JSON, v2=True)
        )
        open_agent_spec(open_agent_spec(sealed))
        metrics.create_counter.assert_not_called()
        warnings.assert_not_called()

    def test_metrics_failure_never_fails_the_open(
        self, worker_env: AgentKeyPair, metrics: Any
    ) -> None:
        metrics.create_counter.side_effect = RuntimeError("backend down")
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        assert open_agent_spec(spec) is spec

    def test_same_plaintext_spec_counted_once_across_readers(
        self, worker_env: AgentKeyPair, metrics: Any, warnings: Any
    ) -> None:
        # The SDR source opens the spec, then its secret-store probe opens it
        # again: one plaintext receipt, not two.
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        open_agent_spec(spec)
        open_agent_spec(spec)
        assert metrics.create_counter.return_value.add.call_count == 1
        warnings.assert_called_once()

    async def test_resolution_counts_once(
        self, worker_env: AgentKeyPair, metrics: Any
    ) -> None:
        from application_sdk.credentials.agent import resolve_agent_credential

        store = _store_with(
            **{"atlan/dev/cloudsql": _bundle(username="u", password="p", database="d")}
        )
        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        await resolve_agent_credential(spec, store)
        assert metrics.create_counter.return_value.add.call_count == 1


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
