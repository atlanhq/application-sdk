"""Tests for per-key secret store access in the agent credential path.

Covers ``key-type: single-key`` per-field lookups, ``_fetch_per_key_bundle``
in isolation, the bounded concurrency of single-key probes (BLDX-1594), and the
``check_secret_store_access`` preflight probe.
"""

from __future__ import annotations

import hashlib
from typing import Any, ClassVar
from urllib.parse import quote

import httpx
import msgspec
import pytest

from application_sdk.credentials.agent import (
    _fetch_per_key_bundle,
    _substitute,
    check_secret_store_access,
    resolve_agent_credential,
    resolve_agent_json,
)
from application_sdk.credentials.spec import AgentCredentialSpec
from application_sdk.errors.leaves import ColdStartRaceError
from application_sdk.infrastructure.secrets import (
    SecretStoreError,
    SecretStoreUnavailableError,
    SecretStoreUnreachableError,
)
from application_sdk.testing.mocks import MockSecretStore
from tests.unit.credentials._agent_support import (  # noqa: F401
    CLOUDSQL_POSTGRES_AGENT_JSON,
    _bundle,
    _no_bundle_fetch_retry,
    _store_with,
)


class TestSingleKeyMode:
    """``key-type: single-key`` — per-field lookups against the secret store.

    Each non-literal string field value is treated as its own secret store
    entry, so apps backed by ``secretstores.local.env`` can use one env
    var per credential field instead of bundling everything into a single
    JSON-encoded env var.
    """

    async def test_resolves_each_ref_key_independently(self) -> None:
        """Each ref-key is fetched as its own secret store entry."""
        store = _store_with(
            ATLAN_USER="real_user",
            ATLAN_PASS="real_pw",
        )
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "host": "h.example.com",
                "port": 5432,
                "basic.username": "ATLAN_USER",
                "basic.password": "ATLAN_PASS",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"
        assert resolved["password"] == "real_pw"
        # Literal fields untouched.
        assert resolved["host"] == "h.example.com"
        assert resolved["port"] == 5432
        assert resolved["authType"] == "basic"
        assert resolved["credentialSource"] == "agent"

    async def test_takes_precedence_over_secret_path_when_both_set(self) -> None:
        """If both ``key-type: single-key`` and ``secret-path`` are set,
        single-key wins — no bundle fetch happens, even if the path would
        have resolved.
        """
        store = _store_with(
            ATLAN_USER="real_user",
            # Bundle that would have won under multi-key — but single-key
            # mode skips bundle fetch entirely.
            **{"some/bundle": _bundle(ATLAN_USER="bundle_overridden_user")},
        )
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "secret-path": "some/bundle",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        # Per-key resolution used the env-var-style entry, not the bundle.
        assert resolved["username"] == "real_user"

    async def test_missing_secret_falls_back_to_ref_key(self) -> None:
        """v2 parity: a ref-key not present in the store is left as-is.
        Downstream client connect surfaces a meaningful error.
        """
        store = _store_with(ATLAN_USER="real_user")  # ATLAN_PASS missing
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
                "basic.password": "ATLAN_PASS",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"
        assert resolved["password"] == "ATLAN_PASS"  # ref-key preserved

    async def test_store_error_on_probe_stops_resolution(self) -> None:
        """A probe whose lookup *fails* (as opposed to finding no key) must stop
        resolution (FND-4077). Skipping it would leave the ref-key in place and
        send it to the source as the password: an auth failure blamed on the
        user, plus a burned lockout attempt.
        """

        class ProbeStore:
            calls: ClassVar[list[str]] = []

            async def get_optional(self, name: str) -> str | None:
                self.calls.append(name)
                if name == "BOOM":
                    raise RuntimeError("transient store glitch")
                if name == "ATLAN_USER":
                    return "real_user"
                return None

        store = ProbeStore()
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
                "basic.password": "BOOM",
            }
        ).decode()

        with pytest.raises(SecretStoreError) as exc_info:
            await resolve_agent_json(agent_json, store)  # type: ignore[arg-type]

        # Hash-labelled and cause-free: the ref-key never rides along.
        assert "BOOM" not in str(exc_info.value)
        assert exc_info.value.secret_name == (
            f"sha256:{hashlib.sha256(b'BOOM').hexdigest()[:8]}"
        )
        assert exc_info.value.cause is None
        assert exc_info.value.__cause__ is None

    @staticmethod
    def _dapr_store_answering(messages: dict[str, str]):
        """A real ``DaprSecretStore`` whose sidecar answers each key with a
        500/``ERR_SECRET_GET`` carrying ``messages[key]`` as the backend error,
        or with the secret itself when the answer starts with ``value:``."""
        from unittest.mock import MagicMock

        from application_sdk.infrastructure._dapr.client import DaprSecretStore

        async def _get_secret(store_name: str, key: str) -> dict[str, str]:
            answer = messages[key]
            if answer.startswith("value:"):
                return {key: answer.removeprefix("value:")}
            req = httpx.Request("GET", "http://localhost:3500/v1.0/secrets/x/y")
            resp = httpx.Response(
                500,
                request=req,
                json={
                    "errorCode": "ERR_SECRET_GET",
                    "message": f"failed getting secret with key {key} from "
                    f"secret store secretstore: {answer}",
                },
            )
            raise httpx.HTTPStatusError("500", request=req, response=resp)

        client = MagicMock()
        client.get_secret = _get_secret
        return DaprSecretStore(client)

    async def test_dapr_throttled_probe_keeps_value_under_the_legacy_bridge(
        self,
    ) -> None:
        """End to end through the real Dapr adapter. The FND-4407 bridge
        restores SDK <= 3.49 for legacy single-key payloads: a throttle is a
        store answer, so the value is kept like any other refusal.

        The accepted cost, pinned here so it stays visible: a throttled *real*
        ref-key (``ATLAN_PASS``) is sent as the value, the FND-4077 case.
        Declared (format-2) refs never take this path; a throttle there stops
        resolution and retries."""
        store = self._dapr_store_answering(
            {
                "ATLAN_USER": "value:real_user",
                "ATLAN_PASS": "couldn't get secret: api error "
                "ThrottlingException: Rate exceeded",
                "analytics": "couldn't get secret: ResourceNotFoundException: "
                "Secrets Manager can't find the specified secret.",
            }
        )
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
                "basic.password": "ATLAN_PASS",
                "extra.database": "analytics",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"
        assert resolved["password"] == "ATLAN_PASS"
        assert resolved["extra"]["database"] == "analytics"

    async def test_dapr_rejected_probe_keeps_value_under_the_legacy_bridge(
        self,
    ) -> None:
        """End to end through the real Dapr adapter. FND-4077 made a store
        answer other than "not found" fatal. The FND-4407 bridge keeps the
        value for *legacy* single-key payloads, which can't say which fields are
        ref-keys: stores that reject plain values failed unchanged configs.

        The accepted cost, pinned here so it stays visible: a *real* ref-key
        (``ATLAN_PASS``) that the store denies is sent as the value, as on
        SDK <= 3.49. Declared (format-2) refs never take this path; they fail
        strictly."""
        store = self._dapr_store_answering(
            {
                "ATLAN_USER": "value:real_user",
                "ATLAN_PASS": "couldn't get secret: AccessDeniedException: "
                "not authorized to perform secretsmanager:GetSecretValue",
                "analytics": "couldn't get secret: ResourceNotFoundException: "
                "Secrets Manager can't find the specified secret.",
            }
        )
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
                "basic.password": "ATLAN_PASS",
                "extra.database": "analytics",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"
        assert resolved["password"] == "ATLAN_PASS"
        assert resolved["extra"]["database"] == "analytics"

    async def test_dapr_absent_probe_still_falls_through(self) -> None:
        """The other half: a not-found-shaped ``ERR_SECRET_GET`` is still an
        absence, so an inline literal keeps its value."""
        store = self._dapr_store_answering(
            {
                "ATLAN_USER": "value:real_user",
                "analytics": "secret analytics not found",
            }
        )
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
                "extra.database": "analytics",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        assert resolved["username"] == "real_user"
        assert resolved["extra"]["database"] == "analytics"

    async def test_transient_probe_failure_is_retried_not_misclassified(
        self, fast_dapr_cold_start_retry
    ) -> None:
        """A cold-start SecretStoreUnavailableError during a single-key probe
        must be retried, not silently treated as "key not in store" — that
        would misclassify a transient infra outage as a definitive absence.
        """
        calls = {"n": 0}

        class ColdThenReady:
            async def get_optional(self, name: str) -> str | None:
                calls["n"] += 1
                if calls["n"] < 3:
                    raise SecretStoreUnavailableError(name)
                return "real_user" if name == "ATLAN_USER" else None

        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, ColdThenReady())  # type: ignore[arg-type]

        assert resolved["username"] == "real_user"
        assert calls["n"] == 3  # rode out the two cold failures, not skipped

    async def test_persistent_transient_failure_raises_not_silently_swallowed(
        self, deterministic_dapr_cold_start_deadline
    ) -> None:
        """Single-key probing must not silently proceed with an incomplete
        credential when the secret store genuinely never answers — same
        swallow already fixed for the vault sibling (see
        test_agent_single_key_mode_outage_raises_not_silently_swallowed in
        test_credential_vault.py). An exhausted cold-start outage must
        raise, not fall back to the literal ref-key placeholder.

        Because the outage persists past the whole budget, it surfaces as the
        TERMINAL ``SecretStoreUnreachableError``, not the transient
        ``SecretStoreUnavailableError`` — waited the whole budget, done waiting.
        """
        calls = {"n": 0}

        class AlwaysDown:
            async def get_optional(self, name: str) -> str | None:
                calls["n"] += 1
                raise SecretStoreUnavailableError(name)

        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": "ATLAN_USER",
            }
        ).decode()

        with pytest.raises(SecretStoreUnreachableError) as exc_info:
            await resolve_agent_json(agent_json, AlwaysDown())  # type: ignore[arg-type]

        # Retried once, then gave up at the deadline — same budget as every
        # other call site.
        assert calls["n"] == 2

        # Terminal type, but still a ColdStartRaceError so the probe aggregator
        # routes it and NOT the transient type.
        assert isinstance(exc_info.value, ColdStartRaceError)
        assert not isinstance(exc_info.value, SecretStoreUnavailableError)

        # The raised exception must not carry the raw ref-key — it's
        # rebuilt with a hashed label before propagating, not the original
        # the store raised, and no cause is attached.
        assert "ATLAN_USER" not in str(exc_info.value)
        assert exc_info.value.secret_name != "ATLAN_USER"
        assert exc_info.value.cause is None

    async def test_store_error_does_not_leak_ref_key_in_logs(self) -> None:
        """When a store error during a single-key probe keeps the value
        (FND-4407 bridge), the WARNING must not leak the raw ref-key. The
        store error renders the ref-key both as ``secret=<key>`` and echoed
        inside the message (mirroring real Dapr backends), so a naive
        ``exc_info=True`` would undo the sha256 hashing.
        """
        from unittest.mock import patch

        ref_key = "SNOWFLAKE_PROD_PASSWORD"
        expected_hash = hashlib.sha256(ref_key.encode()).hexdigest()[:8]

        class OutageStore:
            async def get_optional(self, name: str) -> str | None:
                # Mirror DaprSecretStore.get(): message embeds the backend
                # cause (which echoes the key name) and secret_name=<key>.
                raise SecretStoreError(
                    f"Failed to get secret: access denied for key {name}",
                    secret_name=name,
                    cause=PermissionError(f"vault rejected {name}"),
                )

        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.password": ref_key,
            }
        ).decode()

        with patch(
            "application_sdk.infrastructure._single_key_probe.logger"
        ) as mock_logger:
            resolved = await resolve_agent_json(agent_json, OutageStore())  # type: ignore[arg-type]

        assert resolved["password"] == ref_key  # kept as entered

        mock_logger.warning.assert_called_once()
        logged = " ".join(str(arg) for arg in mock_logger.warning.call_args.args)
        # (1) raw ref-key never appears anywhere in the log record ...
        assert ref_key not in logged
        # (2) ... the hash prefix is what identifies it instead ...
        assert f"sha256:{expected_hash}" in logged
        # (3) ... and the store-failure diagnosis still survives.
        assert "Traceback" in logged
        assert "PermissionError" in logged

    async def test_url_encoded_ref_key_does_not_leak_in_logs(self) -> None:
        """A ref-key with a URL-unsafe character (``/``, common in
        Vault/AWS-Secrets-Manager-style path keys) must also be scrubbed in
        its percent-encoded form. ``response.raise_for_status()`` — the real
        production call site, see ``AsyncDaprClient.get_secret`` — builds its
        message as ``"... for url '<request.url>'"``, and the request URL
        was built via ``quote(key, safe="")`` (mirroring
        ``AsyncDaprClient.get_secret``'s own encoding), so the raw-value
        regex alone would miss the encoded form embedded there.
        """
        from unittest.mock import patch

        ref_key = "snowflake/prod/password"
        encoded_key = quote(ref_key, safe="")
        expected_hash = hashlib.sha256(ref_key.encode()).hexdigest()[:8]

        class OutageStore:
            async def get_optional(self, name: str) -> str | None:
                req = httpx.Request(
                    "GET",
                    f"http://localhost:3500/v1.0/secrets/secretstore/{quote(name, safe='')}",
                )
                resp = httpx.Response(403, request=req)
                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError as http_exc:
                    raise SecretStoreError(
                        f"Failed to get secret: {http_exc}",
                        secret_name=name,
                        cause=http_exc,
                    ) from http_exc
                raise AssertionError("unreachable")

        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.password": ref_key,
            }
        ).decode()

        with patch(
            "application_sdk.infrastructure._single_key_probe.logger"
        ) as mock_logger:
            await resolve_agent_json(agent_json, OutageStore())  # type: ignore[arg-type]

        mock_logger.warning.assert_called_once()
        logged = " ".join(str(arg) for arg in mock_logger.warning.call_args.args)
        assert ref_key not in logged
        assert encoded_key not in logged
        assert f"sha256:{expected_hash}" in logged

    async def test_short_ref_key_does_not_corrupt_unrelated_tokens(self) -> None:
        """The ref-key scrub is token-bounded: a short key like ``DB`` must
        hash its own standalone occurrences without mangling a larger
        identifier (``DB_CONNECTION``) that merely contains it as a prefix.
        """
        from unittest.mock import patch

        ref_key = "DB"

        class OutageStore:
            async def get_optional(self, name: str) -> str | None:
                # Cause text mentions both the bare ref-key and an unrelated
                # token that starts with it.
                raise SecretStoreError(
                    f"Failed to get secret: {name}",
                    secret_name=name,
                    cause=RuntimeError(
                        f"timeout on {name} while reading DB_CONNECTION"
                    ),
                )

        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "basic.username": ref_key,
            }
        ).decode()

        with patch(
            "application_sdk.infrastructure._single_key_probe.logger"
        ) as mock_logger:
            await resolve_agent_json(agent_json, OutageStore())  # type: ignore[arg-type]

        logged = " ".join(str(arg) for arg in mock_logger.warning.call_args.args)
        # Unrelated identifier survives intact (not "sha256:..._CONNECTION").
        assert "DB_CONNECTION" in logged

    async def test_walks_nested_extra_dict_one_level(self) -> None:
        """v2-style nested ``extra: {k: ref}`` is also probed."""
        store = _store_with(ROLE_REF="real_role")
        spec = AgentCredentialSpec.model_validate(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "extra": {
                    "database": "real_db",
                    "compiled_url": "literal-url",
                    "role": "ROLE_REF",
                },
            }
        )

        resolved = await resolve_agent_credential(spec, store)

        assert resolved["extra"]["role"] == "real_role"
        assert resolved["extra"]["database"] == "real_db"
        assert resolved["extra"]["compiled_url"] == "literal-url"

    async def test_literal_keys_never_probed(self) -> None:
        """``host``, ``port``, ``aws-region``, etc. must never be sent to
        the secret store — they are literal config, not refs.
        """

        store = MockSecretStore()
        spec = AgentCredentialSpec.model_validate(
            {
                "agent-name": "test-agent",
                "key-type": "single-key",
                "auth-type": "basic",
                "host": "h.example.com",
                "port": 5432,
                "aws-region": "ap-south-1",
                "basic.username": "ATLAN_USER",
            }
        )

        await resolve_agent_credential(spec, store)

        # Only the non-literal ref was probed.
        assert store.get_get_optional_calls() == ["ATLAN_USER"]

    async def test_missing_key_type_uses_legacy_paths_unchanged(self) -> None:
        """Backward-compat sanity: without ``key-type: single-key``, the
        existing bundle path runs as before.
        """
        store = _store_with(p=_bundle(username="real_user"))
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "secret-path": "p",
                "auth-type": "basic",
                "basic.username": "username",
            }
        ).decode()

        resolved = await resolve_agent_json(agent_json, store)

        # Resolved via bundle, not per-key — `username` is the bundle key.
        assert resolved["username"] == "real_user"

    async def test_empty_spec_no_lookups(self) -> None:
        """Empty agent spec with single-key set issues no store lookups
        and degrades to literal fallthrough cleanly.
        """

        store = MockSecretStore()
        spec = AgentCredentialSpec.model_validate(
            {"agent-name": "t", "key-type": "single-key"}
        )

        await resolve_agent_credential(spec, store)
        assert store.get_get_optional_calls() == []


class TestFetchPerKeyBundle:
    """Direct unit tests for ``_fetch_per_key_bundle`` in isolation."""

    async def test_dedupes_repeated_ref_keys(self) -> None:
        """If the same ref-key is referenced by multiple fields, only one
        store lookup is issued.
        """

        store = MockSecretStore({"SHARED_KEY": "value-of-SHARED_KEY"})
        raw = {
            "username": "SHARED_KEY",
            "password": "SHARED_KEY",
            "auth-type": "basic",
        }

        bundle = await _fetch_per_key_bundle(store, raw)

        assert store.get_get_optional_calls() == ["SHARED_KEY"]
        assert bundle == {"SHARED_KEY": "value-of-SHARED_KEY"}

    async def test_skips_empty_string_values(self) -> None:
        store = _store_with()
        raw: dict[str, Any] = {"username": "", "password": "PWD"}
        bundle = await _fetch_per_key_bundle(store, raw)
        # Empty value never probed, missing PWD silently skipped.
        assert bundle == {}

    async def test_returns_only_resolved_keys(self) -> None:
        store = _store_with(USER="u", PASS="p")
        raw = {"username": "USER", "password": "PASS", "missing": "ABSENT"}
        bundle = await _fetch_per_key_bundle(store, raw)
        assert bundle == {"USER": "u", "PASS": "p"}


class TestCheckSecretStoreAccess:
    """SDR secret-store preflight probe: pass, unreachable, unresolvable-config,
    and nothing-resolved."""

    @staticmethod
    def _spec(**over: Any) -> AgentCredentialSpec:
        base = {"agent-name": "t", "secret-path": "p", "basic.username": "USER_REF"}
        base.update(over)
        return AgentCredentialSpec.model_validate(msgspec.json.encode(base).decode())

    async def test_passes_when_a_secret_resolves(self) -> None:
        class Store:
            async def get(self, name: str) -> str:
                return msgspec.json.encode({"USER_REF": "realuser"}).decode()

        r = await check_secret_store_access(self._spec(), Store())  # type: ignore[arg-type]
        assert r.passed is True
        assert r.store_down is False
        assert r.fatal is False
        assert r.substituted >= 1
        # The bundle was fetched + substituted here; the caller reuses this
        # instead of re-fetching from the store.
        assert r.resolved is not None

    async def test_fails_when_store_is_unreachable(self) -> None:
        class DownStore:
            async def get(self, name: str) -> str:
                raise SecretStoreError("upstream dapr outage")

        r = await check_secret_store_access(self._spec(), DownStore())  # type: ignore[arg-type]
        assert r.passed is False
        # The store itself is the failure: a fatal DEPENDENCY_UNAVAILABLE outage.
        assert r.store_down is True
        assert r.fatal is True
        assert "not accessible" in r.message
        assert r.suggested_action == (
            "Check that the secret store is running and reachable from the SDR worker."
        )

    @pytest.mark.parametrize(
        "stored",
        [
            pytest.param("not-json{", id="not-json"),
            pytest.param("USER_REF=realuser", id="key-value-text"),
            pytest.param(msgspec.json.encode(["realuser"]).decode(), id="json-array"),
        ],
    )
    async def test_non_json_object_secret_is_a_config_gap_not_an_outage(
        self, stored: str
    ) -> None:
        # The store answered: the secret at secret-path exists but is not a
        # JSON object. That is the user's config (PRECONDITION), never a
        # retryable store outage blamed on a store that is reachable.
        from application_sdk.errors import FailureCategory, PreconditionError
        from application_sdk.execution._temporal.sdr import _secret_store_check_row

        class Store:
            async def get(self, name: str) -> str:
                return stored

        r = await check_secret_store_access(self._spec(), Store())  # type: ignore[arg-type]
        assert r.passed is False
        assert r.store_down is False
        assert r.fatal is True
        assert r.resolved is None
        assert r.message == (
            "Configured secret store is accessible, but the secret at "
            "secret-path is not a JSON object."
        )
        assert "not accessible" not in r.message
        assert r.suggested_action is not None
        assert "JSON object" in r.suggested_action

        row = _secret_store_check_row(r)
        assert row.passed is False
        # The row carries the wire form of a PreconditionError, not the
        # SourceUnavailableError an outage maps to.
        assert row.error is not None
        assert row.error.category is FailureCategory.PRECONDITION
        assert row.error.code == PreconditionError.code
        assert row.error.retryable is False

    async def test_fails_when_nothing_resolves(self) -> None:
        class EmptyStore:
            async def get(self, name: str) -> str:
                return msgspec.json.encode(
                    {}
                ).decode()  # reachable, but no matching keys

        r = await check_secret_store_access(self._spec(), EmptyStore())  # type: ignore[arg-type]
        assert r.passed is False
        # Store is fine, nothing resolved: NOT fatal (fields fall back to
        # literals) and NOT a store outage.
        assert r.store_down is False
        assert r.fatal is False
        assert r.substituted == 0
        assert r.resolved is not None
        assert r.suggested_action == (
            "Check that the configured secret keys and secret-path exist in the store."
        )

    async def test_fails_when_no_store_configured(self) -> None:
        # No secret store configured is a permanent config gap, not a transient
        # outage: store_down is False so the row is a (non-retryable)
        # PreconditionError, not a retryable SourceUnavailableError.
        r = await check_secret_store_access(self._spec(), None)
        assert r.passed is False
        assert r.store_down is False
        assert r.fatal is True
        assert r.suggested_action == "Configure a secret store on the SDR deployment."

    async def test_fails_when_multi_key_has_no_secret_path(self) -> None:
        # Multi-key (non single-key) with no secret-path: the ref-keys have
        # nowhere to resolve from, so the credentials can't be used.
        class Store:
            async def get(self, name: str) -> str:
                return msgspec.json.encode({}).decode()

        spec = self._spec(**{"secret-path": ""})
        assert spec.secret_path == "" and spec.key_type != "single-key"
        r = await check_secret_store_access(spec, Store())  # type: ignore[arg-type]
        assert r.passed is False
        # Fatal (credentials can't resolve), but the store is never contacted —
        # this is a config gap (PRECONDITION), NOT a store outage.
        assert r.store_down is False
        assert r.fatal is True
        assert "secret-path" in r.message
        assert r.suggested_action == "Set secret-path on the connection's credentials."


class TestSingleKeyProbeConcurrency:
    """Single-key probes must overlap, stay bounded, and fail loudly on a
    store-wide fault (BLDX-1594).

    A missing-key probe costs a full Dapr retry ladder, because Dapr answers
    "no such key" with a 500 that the transport retries blind. Serial probing
    therefore made credential resolution cost *ladder x number of
    literal-valued fields*, which exhausted the fixed ``prime_sql_auth``
    activity budget before the source was ever contacted.
    """

    @staticmethod
    def _spec(**fields: Any) -> AgentCredentialSpec:
        return AgentCredentialSpec.model_validate(
            {"agent-name": "t", "key-type": "single-key", **fields}
        )

    async def test_probes_run_concurrently_not_serially(self) -> None:
        """The whole point of the fix: N slow probes cost ~one probe, not N.

        Asserted via observed overlap rather than wall-clock, so the test
        can't flake on a loaded runner.
        """
        import asyncio

        state = {"in_flight": 0, "max_in_flight": 0}
        gate = asyncio.Event()

        class SlowStore:
            async def get_optional(self, name: str) -> str | None:
                state["in_flight"] += 1
                state["max_in_flight"] = max(state["max_in_flight"], state["in_flight"])
                # Hold every probe open until the last one has arrived, which
                # is only reachable if they genuinely overlap.
                if state["in_flight"] >= 3:
                    gate.set()
                await gate.wait()
                state["in_flight"] -= 1
                return None

        spec = self._spec(
            **{"basic.username": "u-lit", "basic.password": "p-lit", "database": "db"}
        )
        raw = spec.to_raw_dict()

        await asyncio.wait_for(_fetch_per_key_bundle(SlowStore(), raw), timeout=5)

        assert state["max_in_flight"] == 3, (
            "probes did not overlap — they are running serially, which is the "
            "regression this test exists to catch"
        )

    async def test_concurrency_saturates_but_never_exceeds_the_cap(self) -> None:
        """Fan-out is capped so a pathological payload can't burst a cloud
        vault into throttling, but it must actually *reach* the cap.

        Saturating exactly is what makes the cost ``ceil(candidates / cap)``
        ladders: a probe holds its slot for its whole ladder, so a payload
        larger than the cap runs in successive waves. Under-saturating would
        silently add waves.
        """
        import asyncio

        from application_sdk.infrastructure._single_key_probe import (
            MAX_CONCURRENT_SINGLE_KEY_PROBES as CAP,
        )

        state = {"in_flight": 0, "peak": 0, "total": 0}
        wave_full = asyncio.Event()

        class CountingStore:
            async def get_optional(self, name: str) -> str | None:
                state["in_flight"] += 1
                state["total"] += 1
                state["peak"] = max(state["peak"], state["in_flight"])
                # Hold every probe until the cap is reached, so the peak
                # reflects the real limit rather than scheduling luck.
                if state["in_flight"] >= CAP:
                    wave_full.set()
                await wave_full.wait()
                state["in_flight"] -= 1
                return None

        # Twice the cap, so both under- and over-saturation are observable.
        fields = {f"extra.f{i}": f"lit-{i}" for i in range(CAP * 2)}
        raw = self._spec(**fields).to_raw_dict()

        await asyncio.wait_for(_fetch_per_key_bundle(CountingStore(), raw), timeout=5)

        assert state["peak"] == CAP, (
            f"expected the sweep to saturate the cap exactly, saw "
            f"{state['peak']} concurrent probes against a cap of {CAP}"
        )
        assert state["total"] == CAP * 2, "every candidate must still be probed"

    async def test_each_unique_ref_key_probed_exactly_once(self) -> None:
        """De-duplication must survive the concurrent rewrite — the ``seen``
        set used to be mutated inside the probe and relied on serial
        execution, which would race."""
        store = MockSecretStore()
        # Same ref-key referenced by three different fields.
        raw = self._spec(
            **{
                "basic.username": "shared-key",
                "basic.password": "shared-key",
                "database": "shared-key",
                "extra.role": "other-key",
            }
        ).to_raw_dict()

        await _fetch_per_key_bundle(store, raw)

        assert sorted(store.get_get_optional_calls()) == ["other-key", "shared-key"]

    async def test_literal_credentials_inline_still_resolve_to_themselves(
        self,
    ) -> None:
        """Zero fields resolving must NOT be an error.

        Some deployments put literal usernames/passwords directly in the
        workflow config instead of ref-keys, so nothing is ever expected back
        from the store and every probed value is legitimately used as-is.
        Those workflows work today and must keep working.
        """

        raw = self._spec(
            **{
                "basic.username": "svc_reader",
                "basic.password": "hunter2-literal",
                "database": "analytics",
            }
        ).to_raw_dict()

        bundle = await _fetch_per_key_bundle(MockSecretStore(), raw)

        assert bundle == {}
        # The literals survive substitution unchanged.
        resolved, _ = _substitute(raw, bundle)
        assert resolved["basic.password"] == "hunter2-literal"

    async def test_store_answers_keep_values_under_the_legacy_bridge(
        self,
    ) -> None:
        """FND-4407 bridge: a store *answer* that isn't "not found" (throttled,
        denied, invalid name) keeps the legacy value as entered rather than
        failing the run, because the probe can't tell a plain value from a
        ref-key. Declared payloads and the GUID vault path stay strict (see
        ``test_agent_json_declared_sources.py`` / ``test_credential_vault.py``).
        """

        class ThrottledStore:
            async def get_optional(self, name: str) -> str | None:
                raise SecretStoreError(
                    "ThrottlingException: Rate exceeded",
                    secret_name=name,
                    retryable=True,
                )

        raw = self._spec(
            **{"basic.username": "u", "basic.password": "p", "database": "db"}
        ).to_raw_dict()

        assert await _fetch_per_key_bundle(ThrottledStore(), raw) == {}

    async def test_definitive_rejection_keeps_the_value_too(self) -> None:
        """A non-retryable rejection (Dapr 403 ``ERR_PERMISSION_DENIED`` for a
        name outside a scoped policy) is a store answer as well."""

        class RejectingStore:
            async def get_optional(self, name: str) -> str | None:
                raise SecretStoreError("bad binding", secret_name=name, retryable=False)

        raw = self._spec(**{"basic.password": "only-field"}).to_raw_dict()

        assert await _fetch_per_key_bundle(RejectingStore(), raw) == {}

    async def test_partial_resolution_keeps_the_rejected_field(self) -> None:
        """A field the store rejects keeps its value; one it resolves is still
        substituted."""

        class FlakyStore:
            async def get_optional(self, name: str) -> str | None:
                if name == "real-key":
                    return "real-value"
                raise SecretStoreError("vault denied", secret_name=name)

        raw = self._spec(
            **{"basic.password": "real-key", "database": "db-literal"}
        ).to_raw_dict()

        bundle = await _fetch_per_key_bundle(FlakyStore(), raw)

        assert bundle == {"real-key": "real-value"}
        resolved, _ = _substitute(raw, bundle)
        assert resolved["basic.password"] == "real-value"
        assert resolved["database"] == "db-literal"

    async def test_outage_still_raises_when_another_probe_was_kept(self) -> None:
        """The bridge never covers an outage: the store gave no answer at all,
        so the run retries rather than proceeding with unresolved fields."""
        import asyncio

        class MixedStore:
            async def get_optional(self, name: str) -> str | None:
                if name == "first":
                    await asyncio.sleep(0.01)  # completes last
                    raise SecretStoreError("denied", secret_name=name)
                raise SecretStoreUnavailableError(name)

        raw = self._spec(
            **{"basic.username": "first", "basic.password": "second"}
        ).to_raw_dict()

        with pytest.raises(SecretStoreError) as exc_info:
            await _fetch_per_key_bundle(MixedStore(), raw)

        assert isinstance(exc_info.value, ColdStartRaceError)
        assert exc_info.value.secret_name == (
            f"sha256:{hashlib.sha256(b'second').hexdigest()[:8]}"
        )

    async def test_zero_resolved_is_recorded_at_info_not_warning(self) -> None:
        """Zero resolutions is recorded, but at INFO — for a config carrying
        literal credentials inline it is the expected steady state and would
        otherwise warn on every run. (A throttled vault no longer lands here:
        it raises.)"""
        from unittest.mock import patch

        raw = self._spec(**{"basic.password": "p", "database": "db"}).to_raw_dict()

        with patch(
            "application_sdk.infrastructure._single_key_probe.logger"
        ) as mock_logger:
            assert await _fetch_per_key_bundle(MockSecretStore(), raw) == {}

        mock_logger.warning.assert_not_called()
        mock_logger.info.assert_called_once()
        assert "resolved 0 of" in mock_logger.info.call_args.args[0]

    async def test_successful_resolution_is_logged_at_info(self) -> None:
        """Positive-resolution logging: resolution provenance was previously
        only inferable from the absence of DEBUG lines."""
        from unittest.mock import patch

        raw = self._spec(
            **{"basic.password": "real-key", "database": "db-literal"}
        ).to_raw_dict()

        with patch(
            "application_sdk.infrastructure._single_key_probe.logger"
        ) as mock_logger:
            await _fetch_per_key_bundle(MockSecretStore({"real-key": "value"}), raw)

        mock_logger.info.assert_called_once()
        assert mock_logger.info.call_args.args[1:] == (1, 2)

    async def test_cold_start_outage_propagates_even_when_others_resolve(
        self,
    ) -> None:
        """A probe that never got an answer must surface as an outage rather
        than being masked by its siblings' success — and must carry a hashed
        label, not the raw ref-key. With no retry budget the first-contact
        failure exhausts immediately, so it surfaces as the terminal
        ``SecretStoreUnreachableError``."""

        class HalfDownStore:
            async def get_optional(self, name: str) -> str | None:
                if name == "unreachable-key":
                    raise SecretStoreUnavailableError(name)
                return "value"

        raw = self._spec(
            **{"basic.password": "unreachable-key", "database": "fine-key"}
        ).to_raw_dict()

        with pytest.raises(SecretStoreUnreachableError) as exc_info:
            await _fetch_per_key_bundle(HalfDownStore(), raw)

        assert "unreachable-key" not in str(exc_info.value)
        assert "sha256:" in str(exc_info.value)
