"""Shared concrete subclasses and stubs for the ``BaseE2ETest`` unit tests.

The minimal concrete ``BaseE2ETest`` subclass, its connection ref and the
bootstrap/HTTP stubs used across ``test_base_e2e.py``,
``test_base_e2e_setup.py``, ``test_base_e2e_watchdog.py`` and
``test_base_e2e_teardown.py``.
"""

from __future__ import annotations

import pytest

from application_sdk.contracts.types import ConnectionRef
from application_sdk.testing.e2e.base import (
    BaseE2ETest,
)
from application_sdk.testing.e2e.payload import RunMode
from application_sdk.testing.e2e.substitutions import MustacheSubstitutions
from application_sdk.testing.harness.automation_engine import (
    DAGNodeResult,
    DAGRunResult,
    DAGRunStatus,
)
from tests.unit.testing._ae_fakes import run_result


def _stub_bootstrap(monkeypatch: pytest.MonkeyPatch, slug: str = "slug") -> None:
    """Replace the seed-and-publish step, which needs a tenant, with the slug."""

    async def _bootstrap(self: object) -> str:
        return slug

    monkeypatch.setattr(_ConcreteE2ETest, "_bootstrap_workflow", _bootstrap)
    monkeypatch.setattr(
        _ConcreteE2ETest, "_build_ae_payload", lambda self, slug: {"slug": slug}
    )


def _make_connection_ref() -> ConnectionRef:
    return ConnectionRef.model_validate(
        {
            "typeName": "Connection",
            "attributes": {
                "qualifiedName": "default/openapi/test-123",
                "name": "test-conn",
                "connectorName": "openapi",
                "adminUsers": [],
                "adminGroups": [],
                "adminRoles": [],
            },
        }
    )


class _ConcreteE2ETest(BaseE2ETest):
    """Minimal concrete subclass for unit testing BaseE2ETest without setup_method."""

    connector_short_name = "openapi"
    argo_package_name = "@atlan/openapi"
    argo_template_name = "atlan-openapi"
    mode = RunMode.DIRECT
    app_service_url = "http://openapi.svc"

    def _mustache_substitutions(self) -> MustacheSubstitutions:
        return MustacheSubstitutions(connection=_make_connection_ref())


# ---------------------------------------------------------------------------
# setup_method — two-store / RunMode.DIRECT warning
# ---------------------------------------------------------------------------


class _AgentModeE2ETest(_ConcreteE2ETest):
    """Same as _ConcreteE2ETest but RunMode.AGENT — two-store is meaningful here."""

    mode = RunMode.AGENT
    # Skips the $admin-role AtlanClient network lookup in setup_method, which
    # is irrelevant to this test and would otherwise also log a (harmless)
    # warning against the fake tenant URL, muddying the assertion.
    connection_admin_roles = ("test-admin-role-guid",)


# ---------------------------------------------------------------------------
# Stuck-node diagnostics (FND-708)
# ---------------------------------------------------------------------------


def _timed_out_result(
    nodes: list[DAGNodeResult],
    *,
    ceiling: float = 1800.0,
    stalled: float | None = 1311.0,
) -> DAGRunResult:
    return run_result(
        DAGRunStatus.RUNNING,
        *nodes,
        run_id="run-1",
        workflow_slug="slug",
        timed_out_after_seconds=ceiling,
        seconds_since_last_progress=stalled,
    )
