"""Tests for routing agent credentials through CredentialRef and CredentialResolver.

Covers ``CredentialRef.from_workflow_args`` choosing the agent ref and the
agent branch of ``CredentialResolver`` resolving it against a secret store.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import msgspec
import pytest

from application_sdk.credentials.errors import (
    CredentialRoutingError,
)
from application_sdk.credentials.spec import AgentCredentialSpec
from tests.unit.credentials._agent_support import (  # noqa: F401
    CLOUDSQL_POSTGRES_AGENT_JSON,
    _bundle,
    _no_bundle_fetch_retry,
    _store_with,
)

# ---------------------------------------------------------------------------
# CredentialRef.from_workflow_args routing
# ---------------------------------------------------------------------------


class TestCredentialRefFromWorkflowArgs:
    """Unit tests for the ``CredentialRef.from_workflow_args`` factory."""

    def test_agent_method_and_populated_agent_json_makes_agent_ref(self) -> None:
        from application_sdk.credentials.ref import CredentialRef

        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "secret-path": "atlan/dev/cloudsql",
                "basic.username": "u",
            }
        ).decode()
        ref = CredentialRef.from_workflow_args(
            {
                "extraction_method": "agent",
                "agent_json": agent_json,
                "credential_guid": "",
            }
        )
        assert ref.agent_spec is not None
        assert ref.agent_spec.agent_name == "test-agent"
        assert ref.agent_spec.secret_path == "atlan/dev/cloudsql"
        assert ref.credential_guid == ""

    def test_agent_method_accepts_dict_agent_json(self) -> None:
        """The generated Pydantic ``Input`` contracts declare
        ``agent_json: AgentCredentialSpec | None`` but legacy callers
        may pass a dict. The factory handles both shapes.
        """
        from application_sdk.credentials.ref import CredentialRef

        spec_dict = {
            "agent-name": "test-agent",
            "secret-path": "p",
            "basic.username": "u",
        }
        ref = CredentialRef.from_workflow_args(
            {"extraction_method": "agent", "agent_json": spec_dict}
        )
        assert ref.agent_spec is not None
        assert ref.agent_spec.agent_name == "test-agent"

    def test_agent_method_accepts_spec_instance(self) -> None:
        from application_sdk.credentials.ref import CredentialRef

        spec = AgentCredentialSpec.model_validate(CLOUDSQL_POSTGRES_AGENT_JSON)
        ref = CredentialRef.from_workflow_args(
            {"extraction_method": "agent", "agent_json": spec}
        )
        assert ref.agent_spec is not None
        assert ref.agent_spec.agent_name == "cloudsql-postgres-agent"

    def test_agent_method_case_insensitive_and_trimmed(self) -> None:
        from application_sdk.credentials.ref import CredentialRef

        agent_json = msgspec.json.encode(
            {"agent-name": "test", "secret-path": "p"}
        ).decode()
        for method in ("AGENT", "Agent", " agent ", "agent"):
            ref = CredentialRef.from_workflow_args(
                {"extraction_method": method, "agent_json": agent_json}
            )
            assert ref.agent_spec is not None, f"failed for method={method!r}"

    def test_populated_agent_json_without_method_falls_through_to_guid(self) -> None:
        """Strict gate: an upstream bug that populates ``agent_json``
        under a non-agent method doesn't silently take the agent path.
        """
        from application_sdk.credentials.ref import CredentialRef

        ref = CredentialRef.from_workflow_args(
            {
                # No extraction_method.
                "agent_json": msgspec.json.encode(
                    {"agent-name": "test", "secret-path": "p"}
                ).decode(),
                "credential_guid": "my-guid-123",
            }
        )
        assert ref.agent_spec is None
        assert ref.credential_guid == "my-guid-123"

    def test_agent_method_with_empty_agent_json_falls_through_to_guid(self) -> None:
        from application_sdk.credentials.ref import CredentialRef

        for placeholder in ("", "{}", "   "):
            ref = CredentialRef.from_workflow_args(
                {
                    "extraction_method": "agent",
                    "agent_json": placeholder,
                    "credential_guid": "my-guid-123",
                }
            )
            assert ref.agent_spec is None, f"failed for placeholder={placeholder!r}"
            assert ref.credential_guid == "my-guid-123"

    def test_agent_method_with_empty_dict_falls_through_to_guid(self) -> None:
        """Empty dict ``{}`` counts as no agent_json even when typed."""
        from application_sdk.credentials.ref import CredentialRef

        ref = CredentialRef.from_workflow_args(
            {
                "extraction_method": "agent",
                "agent_json": {},
                "credential_guid": "my-guid-123",
            }
        )
        assert ref.agent_spec is None
        assert ref.credential_guid == "my-guid-123"

    def test_direct_method_with_guid_uses_guid_path(self) -> None:
        from application_sdk.credentials.ref import CredentialRef

        ref = CredentialRef.from_workflow_args(
            {
                "extraction_method": "direct",
                "agent_json": "{}",
                "credential_guid": "my-guid-123",
            }
        )
        assert ref.credential_guid == "my-guid-123"
        assert ref.agent_spec is None
        assert ref.name == "my-guid-123"  # legacy ref sets name = guid

    def test_guid_only_no_method(self) -> None:
        from application_sdk.credentials.ref import CredentialRef

        ref = CredentialRef.from_workflow_args({"credential_guid": "g"})
        assert ref.credential_guid == "g"

    def test_warns_naming_itself(self) -> None:
        """The runtime notice names the deprecated method and its replacement."""
        from application_sdk.credentials.ref import CredentialRef

        with pytest.warns(DeprecationWarning) as record:
            CredentialRef.from_workflow_args({"credential_guid": "g"})
        messages = [str(w.message) for w in record]
        assert any(
            m.startswith("CredentialRef.from_workflow_args is deprecated")
            and "CredentialRef.resolve" in m
            and "v4.0.0" in m
            for m in messages
        ), messages
        # The warning points at this caller, not into the SDK.
        assert record[0].filename == __file__

    @pytest.mark.parametrize(
        "workflow_args",
        [
            pytest.param({"credential_guid": "g"}, id="guid-only"),
            pytest.param(
                {"extraction_method": "direct", "credential_guid": "g"}, id="direct"
            ),
            pytest.param(
                {
                    "extraction_method": "agent",
                    "agent_json": msgspec.json.encode(
                        {
                            "agent-name": "a",
                            "secret-path": "p",
                            "basic.username": "u",
                        }
                    ).decode(),
                    "credential_guid": "",
                },
                id="agent-json-string",
            ),
        ],
    )
    def test_notice_migration_works_for_dict_callers(
        self, workflow_args: dict[str, Any]
    ) -> None:
        """The conversion the notice prescribes routes a dict like the old method."""
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.templates.contracts.sql_metadata import ExtractionInput

        with pytest.warns(DeprecationWarning):
            old = CredentialRef.from_workflow_args(workflow_args)
        new = CredentialRef.resolve(ExtractionInput.model_validate(workflow_args))
        assert new.credential_guid == old.credential_guid
        assert (new.agent_spec is None) == (old.agent_spec is None)

    def test_no_routable_source_raises(self) -> None:
        import pytest

        from application_sdk.credentials.ref import CredentialRef

        with pytest.raises(
            CredentialRoutingError, match="No routable credential source"
        ):
            CredentialRef.from_workflow_args({})

        with pytest.raises(
            CredentialRoutingError, match="No routable credential source"
        ):
            CredentialRef.from_workflow_args(
                {"extraction_method": "direct", "agent_json": "", "credential_guid": ""}
            )

    def test_agent_method_but_no_json_and_no_guid_raises(self) -> None:
        import pytest

        from application_sdk.credentials.ref import CredentialRef

        with pytest.raises(
            CredentialRoutingError, match="No routable credential source"
        ):
            CredentialRef.from_workflow_args(
                {"extraction_method": "agent", "agent_json": "{}"}
            )


class TestCredentialResolverAgentBranch:
    """Exercises the agent branch of CredentialResolver."""

    async def test_resolve_raw_agent_ref_returns_flat_dict_with_nested_extra(
        self,
    ) -> None:
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver

        store = _store_with(
            **{
                "atlan/dev/cloudsql": _bundle(
                    username="real_pg_user",
                    password="real_pg_password",
                    database="real_pg_db",
                )
            }
        )
        ref = CredentialRef.from_workflow_args(
            {
                "extraction_method": "agent",
                "agent_json": CLOUDSQL_POSTGRES_AGENT_JSON,
            }
        )
        resolver = CredentialResolver(store)

        resolved = await resolver.resolve_raw(ref)

        assert resolved["host"] == "34.122.182.89"
        assert resolved["port"] == 5432
        assert resolved["username"] == "real_pg_user"
        assert resolved["password"] == "real_pg_password"
        assert resolved["authType"] == "basic"
        assert resolved["credentialSource"] == "agent"
        assert resolved["extra"]["database"] == "real_pg_db"

    async def test_resolve_raw_legacy_guid_ref_still_works(self) -> None:
        """Legacy GUID refs resolve via DaprCredentialVault — agent branch
        is additive, not a replacement.
        """
        from unittest.mock import MagicMock, patch

        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver

        store = _store_with()  # empty — vault handles GUID resolution
        ref = CredentialRef.from_workflow_args(
            {"extraction_method": "direct", "credential_guid": "my-guid-123"}
        )
        resolver = CredentialResolver(store)

        mock_vault = MagicMock()
        mock_vault.get_credentials = AsyncMock(
            return_value={"username": "real_user", "host": "h"}
        )
        mock_dapr = MagicMock()
        mock_dapr.close = AsyncMock()

        with (
            patch(
                "application_sdk.infrastructure.DaprCredentialVault",
                MagicMock(return_value=mock_vault),
            ),
            patch(
                "application_sdk.infrastructure._dapr.http.AsyncDaprClient",
                MagicMock(return_value=mock_dapr),
            ),
        ):
            resolved = await resolver.resolve_raw(ref)

        assert resolved == {"username": "real_user", "host": "h"}
        mock_vault.get_credentials.assert_called_once_with("my-guid-123")

    async def test_resolve_typed_agent_ref_uses_auth_type_for_parser(self) -> None:
        """When ``credential_type`` is empty on an agent ref (which is
        what ``from_workflow_args`` produces), the resolver reads
        ``auth_type`` from the spec to pick the registry parser.
        """
        from application_sdk.credentials.ref import CredentialRef
        from application_sdk.credentials.resolver import CredentialResolver
        from application_sdk.credentials.types import BasicCredential

        store = _store_with(p=_bundle(username="real_user", password="real_pw"))
        agent_json = msgspec.json.encode(
            {
                "agent-name": "test-agent",
                "secret-path": "p",
                "auth-type": "basic",
                "basic.username": "username",
                "basic.password": "password",
            }
        ).decode()
        ref = CredentialRef.from_workflow_args(
            {"extraction_method": "agent", "agent_json": agent_json}
        )
        resolver = CredentialResolver(store)

        cred = await resolver.resolve(ref)
        assert isinstance(cred, BasicCredential)
        assert cred.username == "real_user"
        assert cred.password == "real_pw"
