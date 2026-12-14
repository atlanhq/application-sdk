"""Tests for .github/scripts/e2e_tenant_app.py and e2e_tenant_api.py.

The HTTP seam is stubbed at ``TenantClient.request`` — the single place every
tenant call funnels through — so the branch logic (converge-by-version, the
credential hint on 401, the scan-gate hint, terminal vs timed-out deployments,
the version-mismatch failure) is exercised for real while nothing leaves the
process.
"""

from __future__ import annotations

import argparse
import builtins
import importlib.util
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import e2e_tenant_app as app
import pytest
import stamp_build_identity
from e2e_tenant_api import Response, TenantApiError, TenantClient

_TENANT = "https://example-tenant.atlan.test"
_APP_ID = "019d1f6b-6fea-7db3-96d8-e61e159d0351"
_IMAGE = "ghcr.io/atlanhq/atlan-openapi-app:sdr-test-abc12345"
_VERSION = "sdr-test-abc12345"
_REPO = "https://github.com/atlanhq/atlan-openapi-app"


# ── Typed HTTP stub ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class StubRoute:
    """One canned response, matched on method + a path fragment."""

    method: str
    path_fragment: str
    response: Response


@dataclass
class StubCall:
    method: str
    path: str
    body: dict[str, object] | None


@dataclass
class StubTransport:
    """Serves ``routes`` in order; each route is consumed once unless ``sticky``.

    Ordered-and-consumed rather than a dict keyed by path so a test can script a
    sequence against the SAME path — which is exactly what polling a deployment
    to a terminal state looks like.
    """

    routes: list[StubRoute]
    sticky: list[StubRoute] = field(default_factory=list)
    calls: list[StubCall] = field(default_factory=list)

    # No `self`-of-TenantClient parameter: assigning a BOUND method onto the
    # class means attribute lookup returns an already-bound object, so the
    # descriptor protocol never runs and the TenantClient instance is not
    # prepended. `client.request("GET", path)` arrives here as
    # `transport.request("GET", path)`.
    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        timeout: int = 60,
    ) -> Response:
        self.calls.append(StubCall(method=method, path=path, body=body))
        for index, route in enumerate(self.routes):
            if route.method == method and route.path_fragment in path:
                return self.routes.pop(index).response
        for route in self.sticky:
            if route.method == method and route.path_fragment in path:
                return route.response
        raise AssertionError(f"unstubbed call: {method} {path}")

    def paths(self, method: str) -> list[str]:
        return [c.path for c in self.calls if c.method == method]

    def body_for(self, fragment: str) -> dict[str, object]:
        for call in self.calls:
            if fragment in call.path and call.body is not None:
                return call.body
        raise AssertionError(f"no request body recorded for a path with {fragment!r}")


def _ok(payload: dict[str, object]) -> Response:
    return Response(status=200, body=payload)


# There is no `_no_sleep` fixture here any more, deliberately. This file used to
# stub `app.time.sleep` to a no-op of its own, which — running after the suite's
# `_no_retry_sleep` in conftest — replaced that fixture's clock-advancing stub
# while leaving its patched `time.monotonic` in place. Every deadline-bounded
# wait then ran without a clock that moves: `test_transport_failure_surfaces_as_
# an_error_not_a_traceback` spun for the full 300s pod budget at 100% of a core
# and peaked at 9.5 GB RSS, because `capsys` buffers a progress line per
# iteration. One fixture owns the clock; see conftest.


@pytest.fixture(autouse=True)
def _creds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("E2E_OAUTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("E2E_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.delenv("ATLAN_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    # Never let a test reach a real token endpoint.
    monkeypatch.setattr(app, "mint_oauth_token", lambda *_a, **_k: "stub.jwt.token")


def _pod_identity(build_id: str, app_name: str = "openapi") -> Response:
    """The envelope the app pod's configmap handler serves (FND-1684)."""
    payload = {"build_id": build_id, "app_name": app_name}
    return _ok(
        {
            "data": {
                "kind": "ConfigMap",
                "apiVersion": "v1",
                "metadata": {"name": app.BUILD_IDENTITY_CONFIGMAP_ID},
                "data": {"config": json.dumps(payload), **payload},
            }
        }
    )


#: The pod-unreachable answer every test gets unless it says otherwise.
#:
#: 404 rather than a match, deliberately: it is what a tenant running an SDK
#: that predates the build-identity route returns, which is the whole fleet on
#: the day this lands. Defaulting to it keeps each test below exercising the
#: layer it was written for, and makes a test that wants the pod layer say so.
_POD_UNREACHABLE = StubRoute(
    "GET",
    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
    Response(status=404, body={"detail": "not found"}),
)


def _wire(monkeypatch: pytest.MonkeyPatch, transport: StubTransport) -> StubTransport:
    monkeypatch.setattr(TenantClient, "request", transport.request)
    # Appended, not prepended: a test that scripts its own build-identity route
    # (sticky or one-shot) still wins, because StubTransport consumes `routes`
    # before consulting `sticky` and scans `sticky` in order.
    if not any(
        _POD_UNREACHABLE.path_fragment in route.path_fragment
        for route in (*transport.routes, *transport.sticky)
    ):
        transport.sticky.append(_POD_UNREACHABLE)
    return transport


def _install_args(**overrides: object) -> argparse.Namespace:
    values = {
        "base_url": _TENANT,
        "app_id": _APP_ID,
        "image": _IMAGE,
        "version": _VERSION,
        "branch": "chrishehim/fnd-31",
        "tenant": "example-tenant",
        "repo_url": _REPO,
        "deploy_config": "",
        "self_deployed_runtime": False,
        "sdk_version": "",
        "entrypoints": "",
        "app_configs": "",
        "release_model": "",
        "created_by": "",
        "scan_wait_seconds": 0,
        # Both retry budgets default to 0 here, and every test that wants a retry
        # opts in. `time.sleep` is stubbed but `time.monotonic` is not, so a
        # nonzero budget against a transport that never succeeds is a hot loop
        # for that many real seconds — a test must either script a success or
        # keep the budget at 0.
        "publish_retry_seconds": 0,
        "install_retry_seconds": 0,
        "timeout_seconds": 600,
        # The real default, not 0: `time.sleep` is stubbed above, so the settle
        # costs nothing here, and 0 would disable the pod-churn tolerance
        # altogether — every test of it would then be testing the wrong branch.
        "settle_seconds": app.DEFAULT_SETTLE_SECONDS,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


# ── Hosted apps ──────────────────────────────────────────────────────────────


def test_install_refuses_a_hosted_app_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(monkeypatch, StubTransport(routes=[]))
    with pytest.raises(app.TenantAppError, match="FND-5588"):
        app.install(_install_args(deploy_config="routeToCommonAPIServer: true\n"))
    assert transport.paths("GET") == []
    assert transport.paths("POST") == []


def test_a_hosted_app_routed_to_the_e2e_host_is_not_refused() -> None:
    app.refuse_hosted_app("routeToCommonAPIServer: true\n", routed=True)
    with pytest.raises(app.TenantAppError, match="--route-to-common-host"):
        app.refuse_hosted_app("routeToCommonAPIServer: true\n")


@pytest.mark.parametrize(
    "deploy_config",
    [
        "",
        "routeToCommonAPIServer: false\n",
        "env_overrides: {}\n",
        "# routeToCommonAPIServer: true\nenv_overrides: {}\n",
    ],
)
def test_a_non_hosted_deploy_config_is_not_refused(deploy_config: str) -> None:
    app.refuse_hosted_app(deploy_config)


def test_main_reports_a_refused_hosted_app(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire(monkeypatch, StubTransport(routes=[]))
    code = app.main(
        [
            "install",
            "--base-url",
            _TENANT,
            "--app-id",
            _APP_ID,
            "--image",
            _IMAGE,
            "--version",
            _VERSION,
            "--branch",
            "main",
            "--tenant",
            "example-tenant",
            "--deploy-config",
            "routeToCommonAPIServer: true\n",
        ]
    )
    assert code == 1
    assert "routeToCommonAPIServer" in capsys.readouterr().err


# ── Converge by version ──────────────────────────────────────────────────────


def test_install_is_a_noop_when_the_tenant_already_runs_the_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok({"version": _VERSION}))]),
    )
    outcome = app.install(_install_args())

    assert outcome.skipped is True
    assert outcome.installed_version == _VERSION
    assert transport.paths("POST") == [], (
        "an already-current tenant must not be re-published or re-installed — "
        "that is what makes running this once per (run x cloud) and again on a "
        "re-run safe"
    )


def test_install_proceeds_when_the_app_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A 404 on info is the "never installed on this tenant" case — FND-31
    # requirement 2 says install rather than fail.
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    _ok({"version_id": "v1", "release_id": "r1"}),
                ),
                StubRoute("GET", "/releases/", _ok({"status": "scan_pending"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ]
        ),
    )
    outcome = app.install(_install_args())

    assert outcome.skipped is False
    assert outcome.deployment_id == "d1"
    assert outcome.installed_version == _VERSION
    assert outcome.release_status == "scan_pending"
    assert transport.body_for("/install") == {
        "version_id": "v1",
        "force_install": True,
    }


def test_install_scopes_the_registration_to_the_one_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({"version": "older"})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    app.install(_install_args())

    body = transport.body_for("/marketplace/publish")
    assert body["allowed_tenants"] == ["example-tenant"], (
        "a per-PR e2e version must be reachable only by its own e2e tenant"
    )
    assert "target_channel" not in body
    assert "commit_sha" not in body


def test_install_opts_only_its_own_tenant_in_to_store_assertions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FND-3571: the registration carries env_overrides.<tenant> setting
    ATLAN_STORE_ASSERT_ENABLED, keyed by the same tenant it is scoped to."""
    yaml = pytest.importorskip("yaml")
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({"version": "older"})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    app.install(_install_args(deploy_config="replicas: 2\n"))

    config = yaml.safe_load(transport.body_for("/marketplace/publish")["config"])
    assert config == {
        "replicas": 2,
        "env_overrides": {"example-tenant": {"ATLAN_STORE_ASSERT_ENABLED": "true"}},
    }


@pytest.mark.parametrize(
    ("deploy_config", "expected"),
    [
        pytest.param(
            "",
            {"env_overrides": {"t1": {"ATLAN_STORE_ASSERT_ENABLED": "true"}}},
            id="empty",
        ),
        pytest.param(
            "env_overrides:\n  t1: {A: '1'}\n  t2: {B: '2'}\nreplicas: 1\n",
            {
                "env_overrides": {
                    "t1": {"A": "1", "ATLAN_STORE_ASSERT_ENABLED": "true"},
                    "t2": {"B": "2"},
                },
                "replicas": 1,
            },
            id="merges-existing-overrides",
        ),
        pytest.param(
            "env_overrides:\n  t1: {ATLAN_STORE_ASSERT_ENABLED: 'false'}\n",
            {"env_overrides": {"t1": {"ATLAN_STORE_ASSERT_ENABLED": "true"}}},
            id="wins-over-an-app-opt-out",
        ),
    ],
)
def test_store_assert_override_merges_into_the_deploy_config(
    deploy_config: str, expected: dict[str, object]
) -> None:
    yaml = pytest.importorskip("yaml")
    merged = app.with_store_assert_override(deploy_config, "t1")
    assert yaml.safe_load(merged) == expected


def test_store_assert_override_on_an_empty_config_needs_no_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-leg venv may lack PyYAML; the common empty case must not need it."""
    real_import = builtins.__import__

    def _no_yaml(name: str, *args: object, **kwargs: object) -> object:
        if name == "yaml":
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_yaml)
    assert app.with_store_assert_override("", "t1") == (
        'env_overrides:\n  "t1":\n    ATLAN_STORE_ASSERT_ENABLED: "true"\n'
    )


@pytest.mark.parametrize(
    "deploy_config",
    [
        pytest.param("- a\n- b\n", id="not-a-mapping"),
        pytest.param("env_overrides: [t1]\n", id="overrides-not-a-mapping"),
        pytest.param("env_overrides:\n  t1: on\n", id="tenant-entry-not-a-mapping"),
    ],
)
def test_store_assert_override_refuses_a_malformed_deploy_config(
    deploy_config: str,
) -> None:
    pytest.importorskip("yaml")
    with pytest.raises(app.TenantAppError):
        app.with_store_assert_override(deploy_config, "t1")


# ── common-app-server route (FND-5377) ───────────────────────────────────────


def test_common_host_route_sets_the_targeted_release_flag() -> None:
    yaml = pytest.importorskip("yaml")
    merged = app.with_common_host_route(
        "routeToCommonAPIServer: true\nenv:\n  A: '1'\n"
    )
    assert yaml.safe_load(merged) == {
        "routeToCommonAPIServer": True,
        "env": {"A": "1"},
        "routeToCommonAPIServerOnTargetedRelease": "common-api-server-e2e",
    }


@pytest.mark.parametrize(
    "deploy_config",
    [
        pytest.param("", id="empty"),
        pytest.param("- a\n", id="not-a-mapping"),
        pytest.param("env: {}\n", id="no-route-flag"),
        pytest.param("routeToCommonAPIServer: false\n", id="route-flag-off"),
        pytest.param("routeToCommonAPIServer: 'true'\n", id="route-flag-a-string"),
    ],
)
def test_common_host_route_refuses_an_app_that_does_not_route_there(
    deploy_config: str,
) -> None:
    pytest.importorskip("yaml")
    with pytest.raises(app.TenantAppError):
        app.with_common_host_route(deploy_config)


@pytest.mark.parametrize("route", [True, False])
def test_the_install_adds_the_route_flag_only_when_asked(route: bool) -> None:
    yaml = pytest.importorskip("yaml")
    args = argparse.Namespace(
        deploy_config="routeToCommonAPIServer: true\n", route_to_common_host=route
    )
    merged = yaml.safe_load(app._install_deploy_config(args, "t1"))
    assert merged["env_overrides"] == {"t1": {"ATLAN_STORE_ASSERT_ENABLED": "true"}}
    assert ("routeToCommonAPIServerOnTargetedRelease" in merged) is route


def test_the_route_key_and_host_match_what_local_marketplace_reads() -> None:
    # Cross-repo contract: local-marketplace's route_target() reads this key and
    # accepts only this host name.
    assert (
        app.COMMON_HOST_TARGETED_ROUTE_FLAG == "routeToCommonAPIServerOnTargetedRelease"
    )
    assert app.COMMON_HOST_E2E == "common-api-server-e2e"


def test_the_cli_parses_records_only_for_install_and_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(
        app, "install", lambda a: seen.append(a) or app.InstallOutcome(version="v")
    )
    monkeypatch.setattr(app, "verify", lambda a: seen.append(a) or "v")
    monkeypatch.setattr(app, "set_outputs", lambda *args, **kwargs: None)
    assert (
        app.main(
            [
                "install",
                "--base-url",
                _TENANT,
                "--image",
                "i",
                "--version",
                "v",
                "--branch",
                "b",
                "--tenant",
                "t1",
                "--records-only",
                "true",
            ]
        )
        == 0
    )
    assert app.main(["verify", "--base-url", _TENANT, "--expected", "v"]) == 0
    assert (
        app.main(
            [
                "verify",
                "--base-url",
                _TENANT,
                "--expected",
                "v",
                "--records-only",
                "true",
            ]
        )
        == 0
    )
    assert [a.records_only for a in seen] == [True, False, True]


def test_the_cli_parses_the_route_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(
        app, "install", lambda a: seen.append(a) or app.InstallOutcome(version="v")
    )
    monkeypatch.setattr(app, "set_outputs", lambda *args, **kwargs: None)
    base = [
        "install",
        "--base-url",
        _TENANT,
        "--image",
        "i",
        "--version",
        "v",
        "--branch",
        "b",
        "--tenant",
        "t1",
    ]
    assert app.main(base) == 0
    assert app.main([*base, "--route-to-common-host", "true"]) == 0
    assert [a.route_to_common_host for a in seen] == [False, True]


def _publish_route_stub() -> StubTransport:
    return StubTransport(
        routes=[
            StubRoute("GET", "/info", _ok({"version": "older"})),
            StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
            StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
            StubRoute("GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})),
            StubRoute("GET", "/info", _ok({"version": _VERSION})),
        ],
        sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
    )


def test_install_forwards_sdr_capability_and_app_configs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FND-4909: the release path sends both; e2e must register the same shape.

    Both used to be accepted here and passed by no workflow, so every e2e
    version was registered without connector forms and as not SDR-capable.
    """
    pytest.importorskip("yaml")
    transport = _wire(monkeypatch, _publish_route_stub())
    app.install(_install_args(self_deployed_runtime=True, app_configs="e30="))
    body = transport.body_for("/marketplace/publish")
    assert body["app_configs"] == "e30="
    assert str(body["config"]).startswith("self_deployed_runtime: true\n")


def test_install_never_sends_commit_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one release field e2e leaves out — see the comment in install().

    An SDK-dispatched e2e builds a connector at the commit its release came from,
    so sending commit_sha would register e2e versions GM cannot tell apart from
    that release when it resolves a worker's commit_sha.
    """
    transport = _wire(monkeypatch, _publish_route_stub())
    app.install(_install_args())
    assert "commit_sha" not in transport.body_for("/marketplace/publish")


_INSTALL_REQUIRED = [
    *("--base-url", _TENANT, "--image", _IMAGE, "--version", _VERSION),
    *("--branch", "b", "--tenant", "example-tenant"),
]


def test_install_has_no_commit_sha_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        app.main(["install", *_INSTALL_REQUIRED, "--commit-sha", "0" * 40])
    assert "unrecognized arguments: --commit-sha" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], False),
        (["--self-deployed-runtime"], True),
        (["--self-deployed-runtime", "true"], True),
        (["--self-deployed-runtime", "false"], False),
    ],
)
def test_self_deployed_runtime_takes_the_enable_sdr_output(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: bool
) -> None:
    """The workflow passes parse_atlan_yaml's enable_sdr unconditionally, so the
    flag takes its 'true'/'false' value; a bare flag still means true."""
    seen: list[argparse.Namespace] = []

    def _capture(args: argparse.Namespace) -> object:
        seen.append(args)
        raise app.TenantAppError("stop")

    monkeypatch.setattr(app, "install", _capture)
    assert app.main(["install", *_INSTALL_REQUIRED, *argv]) == 1
    assert seen[0].self_deployed_runtime is expected


@pytest.mark.parametrize("value", ["True", "yes", "1", ""])
def test_self_deployed_runtime_refuses_anything_but_true_or_false(
    capsys: pytest.CaptureFixture[str], value: str
) -> None:
    with pytest.raises(SystemExit):
        app.main(["install", *_INSTALL_REQUIRED, "--self-deployed-runtime", value])
    assert "expected 'true' or 'false'" in capsys.readouterr().err


# ── The scan gate ────────────────────────────────────────────────────────────


def test_install_does_not_wait_for_the_scan_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    _ok({"version_id": "v1", "release_id": "r1"}),
                ),
                StubRoute("GET", "/releases/", _ok({"status": "scan_pending"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ]
        ),
    )
    app.install(_install_args(scan_wait_seconds=0))
    # Exactly one release read (the informational one), no poll loop.
    assert len([p for p in transport.paths("GET") if "/releases/" in p]) == 1


def test_scan_rejection_names_the_flag_that_fixes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    _ok({"version_id": "v1", "release_id": "r1"}),
                ),
                StubRoute("GET", "/releases/", _ok({"status": "scan_pending"})),
                StubRoute(
                    "POST",
                    "/install",
                    Response(status=400, body={"detail": "release is scan_pending"}),
                ),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="scan-wait-seconds"):
        app.install(_install_args())


def test_scan_wait_polls_until_the_scan_leaves_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    _ok({"version_id": "v1", "release_id": "r1"}),
                ),
                StubRoute("GET", "/releases/", _ok({"status": "scan_pending"})),
                StubRoute("GET", "/releases/", _ok({"status": "scan_pending"})),
                StubRoute("GET", "/releases/", _ok({"status": "active"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ]
        ),
    )
    outcome = app.install(_install_args(scan_wait_seconds=300))
    assert outcome.release_status == "active"
    assert len([p for p in transport.paths("GET") if "/releases/" in p]) == 3


# ── Credential diagnosis ─────────────────────────────────────────────────────


@pytest.mark.parametrize("status", [401, 403])
def test_publish_rejection_names_the_oauth_pair_not_the_api_key(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    # The single most likely misconfiguration is reaching for ATLAN_API_KEY here.
    # The error has to say which of two credentials was rejected.
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute(
                    "POST", "/marketplace/publish", Response(status=status, body={})
                ),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="E2E_OAUTH_CLIENT_ID"):
        app.install(_install_args())


def test_publish_without_a_version_id_fails_rather_than_installing_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute("POST", "/marketplace/publish", _ok({"release_id": "r1"})),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="version_id"):
        app.install(_install_args())


# ── The marketplace service is a shared dependency (FND-760) ─────────────────
# Heracles reports "the marketplace service did not answer me" as HTTP 400
# `code 1000` "Please check your request parameters" — a validation shape for
# something that is not a validation failure. On 2026-08-24 that took four
# connector PRs down in eight minutes across all three clouds. The publish is
# retried through it; a real rejection still fails on the first response.


def _upstream_down(status: int = 400) -> Response:
    """Heracles' body when its own call to the marketplace service did not return.

    Verbatim from the atlan-db2-app / atlan-databricks-app / cloudsql legs, minus
    the requestId — the point of the fixture is that the retryable signal lives in
    `message` and nowhere else.
    """
    return Response(
        status=status,
        body={
            "code": 1000,
            "error": "Please check your request parameters",
            "info": None,
            "message": "error getting response from marketplace service",
        },
    )


def _publish_after(*failures: Response) -> StubTransport:
    """Transport whose publish fails with each of ``failures``, then succeeds."""
    return StubTransport(
        routes=[
            StubRoute("GET", "/info", _ok({})),
            *[StubRoute("POST", "/marketplace/publish", f) for f in failures],
            StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
            StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
            StubRoute("GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})),
            StubRoute("GET", "/info", _ok(_lm_info(_VERSION))),
        ],
        sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
    )


def test_publish_retries_through_the_marketplace_being_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        _publish_after(_upstream_down(), _upstream_down(), _upstream_down()),
    )
    outcome = app.install(_install_args(publish_retry_seconds=240))
    assert outcome.deployment_id == "d1"
    assert len([p for p in transport.paths("POST") if "/publish" in p]) == 4


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_publish_retries_the_transient_statuses(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A body-less 5xx/429 is retried on the status alone — no marker needed."""
    transport = _wire(monkeypatch, _publish_after(Response(status=status, body={})))
    app.install(_install_args(publish_retry_seconds=240))
    assert len([p for p in transport.paths("POST") if "/publish" in p]) == 2


def test_a_real_rejection_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bug this guards: retrying every publish 400.

    Heracles' upstream-failure body IS a 400, so the temptation is to retry the
    status. That would make a genuinely malformed request — and the CI/CD-managed
    provenance guard, which arrives as a 400 too — spend the whole budget before
    reporting the error a human has to read. Only the message discriminates.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    Response(
                        status=400, body={"message": "version is managed by ci/cd"}
                    ),
                ),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="source_repo"):
        app.install(_install_args(publish_retry_seconds=240))
    assert len([p for p in transport.paths("POST") if "/publish" in p]) == 1


def test_a_credential_rejection_is_never_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even carrying the retryable marker. Credentials do not come good on a retry.

    The marker is upstream text, so a reworded or proxied 401 could carry it;
    the status is checked first precisely so that cannot drag an auth failure
    into a four-minute loop and bury the which-credential hint behind it.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute("POST", "/marketplace/publish", _upstream_down(status=401)),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="E2E_OAUTH_CLIENT_ID"):
        app.install(_install_args(publish_retry_seconds=240))
    assert len([p for p in transport.paths("POST") if "/publish" in p]) == 1


@dataclass
class _PublishTimesOutThen:
    """Raises a transport-level error on the first ``failures`` publishes.

    A StubRoute can only carry a Response, and this fault has none: TenantClient
    RAISES on DNS / connect / read-timeout rather than returning a status. So this
    is the only way to reach `_publish`'s `except TenantApiError` arm — the arm
    that covers the anaplan leg, where the marketplace service hung for the full
    60s client timeout instead of answering.
    """

    inner: StubTransport
    failures: int
    seen: int = 0

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        timeout: int = 60,
    ) -> Response:
        if method == "POST" and "/marketplace/publish" in path:
            self.seen += 1
            if self.seen <= self.failures:
                raise TenantApiError(
                    f"POST {path} could not reach {_TENANT}: "
                    "The read operation timed out"
                )
        return self.inner.request(method, path, body=body, timeout=timeout)


def test_publish_retries_a_transport_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # `_wire` on the INNER transport, for its default build-identity route only;
    # the outer patch below is what TenantClient actually calls.
    transport = _PublishTimesOutThen(
        inner=_wire(monkeypatch, _publish_after()), failures=2
    )
    monkeypatch.setattr(TenantClient, "request", transport.request)
    outcome = app.install(_install_args(publish_retry_seconds=240))
    assert outcome.deployment_id == "d1"
    assert transport.seen == 3


def test_publish_budget_exhaustion_says_outage_not_bad_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reaching here means the service stayed down, so the body is misleading.

    Taking "check your request parameters" at face value sends the next person to
    read the publish body for a fault that is not in it — which is exactly the
    hour this failure mode has already cost.
    """
    _wire(
        monkeypatch,
        StubTransport(
            routes=[StubRoute("GET", "/info", Response(status=404, body={}))],
            sticky=[StubRoute("POST", "/marketplace/publish", _upstream_down())],
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.install(_install_args(publish_retry_seconds=0))
    message = str(excinfo.value)
    assert "the payload is not the problem" in message
    assert "outage to raise rather than a run to re-trigger" in message


# ── Reconciliation ───────────────────────────────────────────────────────────


def test_deployment_failure_is_fatal_and_pulls_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET",
                    "/deployments/",
                    _ok({"deployment_status": "FAILED", "message": "ImagePullBackOff"}),
                ),
                StubRoute("GET", "/failure", _ok({"reason": "ImagePullBackOff"})),
                StubRoute("GET", "/events", _ok({"events": "Failed to pull image"})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    with pytest.raises(app.TenantAppError, match="ImagePullBackOff"):
        app.install(_install_args())
    # Both routes: the snapshot is what LM captured at failure time, the events
    # are live and exist even when no snapshot does. See the diagnostics section
    # at the bottom of this file.
    for route in ("/failure", "/events"):
        assert any(route in p for p in transport.paths("GET")), (
            f"a failed deploy must pull {route} into the step log — that is the "
            "only pod-level detail CI can see without vcluster"
        )


def test_deployment_timeout_is_a_failure_not_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An accepted-but-unreconciled deploy IS the silent wrong-version failure this
    # change exists to remove, so a timeout must never pass.
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
            ],
            sticky=[
                StubRoute("GET", "/releases/", Response(status=404, body={})),
                # 404 is the real shape here: a deployment that never reached
                # FAILED has no captured snapshot, which is precisely why the
                # diagnostics fall back to live events.
                StubRoute("GET", "/failure", Response(status=404, body={})),
                StubRoute("GET", "/events", _ok({"events": "0s Normal Pulling"})),
            ],
        ),
    )
    with pytest.raises(app.TenantAppError, match="terminal state"):
        app.install(_install_args(timeout_seconds=0))


def test_transient_deployment_read_is_retried_not_fatal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", Response(status=502, body="bad gateway")
                ),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    assert app.install(_install_args()).installed_version == _VERSION


# ── verify ───────────────────────────────────────────────────────────────────


def _verify_args(expected: str, pod_wait_seconds: int = 0) -> argparse.Namespace:
    # 0 by default so a test that says nothing about the pod wait gets the one
    # read it is actually about, and the tests that ARE about the wait name it.
    # The budget is cheap either way — `_no_retry_sleep` advances the clock by
    # whatever the loop sleeps — but a test reading one pod response should not
    # have to think about thirty.
    return argparse.Namespace(
        base_url=_TENANT,
        app_id=_APP_ID,
        expected=expected,
        pod_wait_seconds=pod_wait_seconds,
    )


def test_verify_passes_on_a_match(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok({"version": _VERSION}))]),
    )
    assert app.verify(_verify_args(_VERSION)) == _VERSION


def test_verify_fails_naming_both_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[StubRoute("GET", "/info", _ok({"version": "sdr-test-old"}))]
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.verify(_verify_args(_VERSION))
    message = str(excinfo.value)
    assert "sdr-test-old" in message and _VERSION in message, (
        "the whole point is that an operator can see the drift without digging"
    )


def test_verify_fails_when_nothing_is_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[StubRoute("GET", "/info", Response(status=404, body={}))]
        ),
    )
    with pytest.raises(app.TenantAppError, match="nothing"):
        app.verify(_verify_args(_VERSION))


# ── The check must not read its own input (FND-1684) ─────────────────────────
#
# `install` skips when LM's install record already names the expected version,
# and `verify` used to read the SAME record. Since the expected version is stable
# per connector SHA, once that record existed every later run on that SHA skipped
# the install AND passed the verify — permanently, whatever the cluster ran. One
# connector SHA can also resolve to more than one image — the tag carries an
# optional digest suffix — so the record can go on naming a build the tenant no
# longer runs.
#
# The tests below pin the three things that had to become true: the pod is asked
# first and decides both ways, a skipped install is not reported as a verified
# one, and the log names the layer that actually established the version.


def test_verify_fails_when_the_pod_reports_a_different_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The install record can agree while the pod disagrees. The pod wins.

    LM's record names the version under test while the pod reports a different
    build. Under the old check that was a pass.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[],
            sticky=[
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity("sdr-test-44daysago"),
                ),
                # Agrees with `--expected`, which is precisely the trap.
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.verify(_verify_args(_VERSION))
    message = str(excinfo.value)
    assert "sdr-test-44daysago" in message and _VERSION in message
    assert app.BUILD_IDENTITY_CONFIGMAP_ID in message, (
        "the message has to say which layer answered, or the next reader goes "
        "back to the marketplace record that agreed"
    )
    assert transport.paths("GET")[0].endswith(app.BUILD_IDENTITY_CONFIGMAP_ID), (
        "the pod is asked FIRST: a record read that happens to agree must not be "
        "able to short-circuit the one layer it cannot fake"
    )


def test_verify_passes_on_the_pod_layer_without_reading_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[],
            sticky=[
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity(_VERSION),
                )
            ],
        ),
    )
    assert app.verify(_verify_args(_VERSION)) == _VERSION
    assert not [p for p in transport.paths("GET") if p.endswith("/info")], (
        "a pod that reports the build under test settles it; reading the "
        "install record as well could only weaken the answer"
    )


def test_verify_records_only_never_asks_the_pod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FND-5377: the build-identity route answers for an app pod, so for
    common-app-server any build it reports belongs to something else."""
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[],
            sticky=[
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity("some-app-build"),
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
        ),
    )
    args = _verify_args(_VERSION)
    args.records_only = True
    assert app.verify(args) == _VERSION
    assert not [
        p for p in transport.paths("GET") if p.endswith(app.BUILD_IDENTITY_CONFIGMAP_ID)
    ]


def test_install_records_only_converges_without_asking_the_pod(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A re-run of the same host build takes the converged path. The pod that
    answers the build-identity route is an app pod, so its build must not fail
    the host install."""
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute(
                    "GET", "/info", _ok({"version": _VERSION, "deployment_id": "d1"})
                ),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
            ],
            sticky=[
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity("some-app-build"),
                )
            ],
        ),
    )
    outcome = app.install(_install_args(records_only=True))
    assert outcome.skipped is True
    assert not [
        p for p in transport.paths("GET") if p.endswith(app.BUILD_IDENTITY_CONFIGMAP_ID)
    ]
    out = capsys.readouterr().out
    assert outcome.verified_layer == app.LAYER_DEPLOYMENT
    assert "::notice::The pod was not asked (--records-only)" in out
    assert "::warning::" not in out


def test_verify_records_only_still_fails_on_the_wrong_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[], sticky=[StubRoute("GET", "/info", _ok({"version": "other"}))]
        ),
    )
    args = _verify_args(_VERSION)
    args.records_only = True
    with pytest.raises(app.TenantAppError, match="other"):
        app.verify(args)


def test_verify_says_which_layer_decided(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pass on the record alone must not print the word the pod earns.

    The step used to print `verified: tenant runs X` after reading an install
    record. That sentence is what let the defect survive review twice.
    """
    _wire(
        monkeypatch,
        StubTransport(
            routes=[], sticky=[StubRoute("GET", "/info", _ok({"version": _VERSION}))]
        ),
    )
    assert app.verify(_verify_args(_VERSION)) == _VERSION
    out = capsys.readouterr().out
    assert app.LAYER_INSTALL_RECORD.upper() in out
    assert "The pod itself was NOT asked" in out


def test_verify_fails_when_the_deployment_never_reconciled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LM writes the install record before the deployment reconciles.

    So a record naming the right version, beside a deployment that FAILED, is
    not a pass — and the deployment record is a layer `verify` did not consult
    at all before this.
    """
    _wire(
        monkeypatch,
        StubTransport(
            routes=[],
            sticky=[
                StubRoute(
                    "GET",
                    "/info",
                    _ok({"installed": {"version": _VERSION, "deployment_id": "d9"}}),
                ),
                StubRoute(
                    "GET",
                    "/deployments/d9",
                    _ok({"deployment_status": "FAILED"}),
                ),
            ],
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.verify(_verify_args(_VERSION))
    assert "FAILED" in str(excinfo.value) and "d9" in str(excinfo.value)


def test_a_skipped_install_reports_the_layer_it_rested_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The converge path is where the circularity started."""
    _wire(
        monkeypatch,
        StubTransport(
            routes=[], sticky=[StubRoute("GET", "/info", _ok({"version": _VERSION}))]
        ),
    )
    outcome = app.install(_install_args())
    assert outcome.skipped is True
    assert outcome.verified_layer == app.LAYER_INSTALL_RECORD, (
        "no pod answer and no deployment record means nothing corroborated the "
        "install record, and the outcome has to say so"
    )
    assert outcome.as_outputs()["verified_layer"] == app.LAYER_INSTALL_RECORD


def test_a_skipped_install_is_corroborated_by_the_pod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[],
            sticky=[
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity(_VERSION),
                ),
            ],
        ),
    )
    outcome = app.install(_install_args())
    assert outcome.skipped is True
    assert outcome.verified_layer == app.LAYER_POD
    assert outcome.pod_build_id == _VERSION


def test_a_skip_is_refused_when_the_pod_contradicts_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[],
            sticky=[
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity("sdr-test-stale111"),
                ),
            ],
        ),
    )
    with pytest.raises(app.TenantAppError, match="sdr-test-stale111"):
        app.install(_install_args())


def test_install_fails_when_the_pod_never_took_the_new_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both records can report success while the pod serving traffic does not.

    LM reporting SUCCEEDED without anything moving is a known shape (DISTR-921),
    so the deployment verdict cannot be the last word either.
    """
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(status=404, body={})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/d1", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[
                StubRoute("GET", "/releases/", Response(status=404, body={})),
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity("sdr-test-previous"),
                ),
            ],
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.install(_install_args())
    assert "sdr-test-previous" in str(excinfo.value)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"deployment_id": "d1"}, id="top-level"),
        pytest.param({"installed": {"deployment_id": "d1"}}, id="installed-nest"),
        pytest.param({"data": {"deploymentId": "d1"}}, id="camel-in-data"),
    ],
)
def test_deployment_id_is_found_wherever_lm_puts_it(payload: dict[str, object]) -> None:
    """LM does not commit to a shape, so the walk reads whichever key is there."""
    assert app.deployment_id_from_info(payload) == "d1"


def test_no_deployment_id_is_a_stated_outcome_not_a_crash() -> None:
    assert app.deployment_id_from_info({"installed": {"version": _VERSION}}) == ""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            {"data": {"data": {"build_id": "t1", "app_name": "openapi"}}},
            "t1",
            id="flattened-keys",
        ),
        pytest.param(
            {"data": {"data": {"config": '{"build_id": "t2"}'}}},
            "t2",
            id="config-string-only",
        ),
        pytest.param(
            {"data": {"data": {"config": "not json"}}}, "", id="unparseable-config"
        ),
        pytest.param({"data": {"data": {}}}, "", id="unstamped-image"),
    ],
)
def test_pod_identity_is_read_from_either_half_of_the_envelope(
    body: dict[str, object], expected: str
) -> None:
    """`data.config` is a JSON string and the keys are repeated beside it.

    Both are read so neither a client that forwards only `config` nor one that
    flattens it can make a reachable pod look unreachable — which would silently
    demote the check to the record layer it exists to stop trusting.
    """
    identity = app.parse_pod_identity(body["data"])  # pyright: ignore[reportArgumentType]
    assert identity.reachable is True
    assert identity.build_id == expected


def test_an_unreachable_pod_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transport fault here must not red a leg for a diagnostic it can skip."""

    def _boom(*_a: object, **_k: object) -> Response:
        raise TenantApiError("connection refused")

    monkeypatch.setattr(TenantClient, "request", _boom)
    identity = app.read_pod_build_identity(TenantClient(base_url=_TENANT, bearer="t"))
    assert identity.reachable is False
    assert "connection refused" in identity.detail


def test_build_identity_ids_agree() -> None:
    """One spelling on both sides of the wire, or the check silently degrades.

    A rename on either side would not fail: the pod would 404 and `verify` would
    fall back to the marketplace records with a warning. That is the failure mode
    this whole change removes, so it gets a test rather than a comment.
    """
    root = Path(__file__).resolve().parents[3]
    sdk = (root / "application_sdk" / "common" / "build_identity.py").read_text()
    assert f'BUILD_IDENTITY_CONFIGMAP_ID = "{app.BUILD_IDENTITY_CONFIGMAP_ID}"' in sdk
    assert f'BUILD_ID_ENV = "{stamp_build_identity.BUILD_ID_ARG}"' in sdk


# ── app_id resolution ────────────────────────────────────────────────────────
# The verify step inside sdr-e2e passes no --app-id: it runs from the app repo
# root, so the script reads atlan.yaml itself rather than a workflow step
# scraping another script's stdout to hand it over.


def test_explicit_app_id_wins() -> None:
    assert app.resolve_app_id(_APP_ID) == _APP_ID


def test_app_id_read_from_atlan_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "atlan.yaml").write_text(
        f"name: openapi\ntype: connector\napp_id: {_APP_ID}\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    assert app.resolve_app_id("") == _APP_ID


def test_missing_atlan_yaml_names_the_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(app.TenantAppError, match=r"no atlan\.yaml"):
        app.resolve_app_id("")


@pytest.mark.parametrize(
    "body",
    [
        "name: openapi\n",
        "name: openapi\napp_id: ''\n",
        "name: openapi\napp_id: '   '\n",
        "- not-a-mapping\n",
    ],
)
def test_atlan_yaml_without_an_app_id_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str
) -> None:
    # An app with no app_id is not registered in the marketplace, so there is
    # nothing to install or verify against — that must not read as "app_id ''"
    # and then compare equal to an equally-absent installed version.
    (tmp_path / "atlan.yaml").write_text(body, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(app.TenantAppError, match="app_id"):
        app.resolve_app_id("")


# ── GM's CI/CD-managed version guard ─────────────────────────────────────────
# GM (core/app/service.py) rejects a version-create that omits `repo` when the app
# has a source_repo on file — every first-party app. And on a *mismatched* repo it
# UPDATES app.source_repo rather than rejecting, so sending the wrong one silently
# repoints the app's provenance. Echoing GM's own value back avoids both.


@pytest.mark.parametrize(
    "info, expected",
    [
        (
            {"source_repo": "https://github.com/atlanhq/atlan-openapi-app"},
            "https://github.com/atlanhq/atlan-openapi-app",
        ),
        (
            {"sourceRepo": "https://github.com/atlanhq/x"},
            "https://github.com/atlanhq/x",
        ),
        (
            {"app": {"source_repo": "https://github.com/atlanhq/y"}},
            "https://github.com/atlanhq/y",
        ),
        (
            {"data": {"app": {"source_repo": "https://github.com/atlanhq/z"}}},
            "https://github.com/atlanhq/z",
        ),
        ({}, ""),
        ({"source_repo": "  "}, ""),
        ({"source_repo": 7}, ""),
    ],
)
def test_registered_source_repo_extraction(
    info: dict[str, object], expected: str
) -> None:
    assert app._registered_source_repo(info) == expected


def test_registered_repo_is_echoed_back_on_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The publish body must carry the repo GM already has on file.

    Without it GM returns "This app's versions are managed by CI/CD" — the actual
    failure observed on the first live run.
    """
    repo = "https://github.com/atlanhq/atlan-openapi-app"
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({"source_repo": repo})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    app.install(_install_args(repo_url=repo))
    assert transport.body_for("/marketplace/publish")["repo"] == repo


@pytest.mark.parametrize(
    "supplied",
    [
        # Same repo, different spelling: case, trailing slash, .git suffix.
        # These must NOT trip the mismatch guard — GitHub treats them as
        # identical, and GM's registered value is still what gets sent.
        "HTTPS://GITHUB.COM/AtlanHQ/Atlan-OpenAPI-App",
        "https://github.com/atlanhq/atlan-openapi-app/",
        "https://github.com/atlanhq/atlan-openapi-app.git",
        "https://github.com/atlanhq/atlan-openapi-app/.git",
    ],
)
def test_equivalent_repo_spelling_is_not_a_mismatch(
    monkeypatch: pytest.MonkeyPatch, supplied: str
) -> None:
    registered = "https://github.com/atlanhq/atlan-openapi-app"
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({"source_repo": registered})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    app.install(_install_args(repo_url=supplied))
    # The registered value is sent back byte-for-byte, not the supplied spelling.
    assert transport.body_for("/marketplace/publish")["repo"] == registered


def test_mismatched_repo_is_refused_rather_than_repointing_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # GM only blocks CROSS-ORG source_repo changes; a same-org mismatch is
    # silently applied. Sending the running repo instead of the app's would
    # repoint the app and break its real CI/CD gating, so this must not proceed.
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute(
                    "GET",
                    "/info",
                    _ok(
                        {"source_repo": "https://github.com/atlanhq/atlan-openapi-app"}
                    ),
                )
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="source_repo"):
        app.install(
            _install_args(repo_url="https://github.com/atlanhq/application-sdk")
        )


def test_supplied_repo_used_when_gm_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # An app with no source_repo is not CI/CD-managed; GM's `if repo:` branch then
    # SETS it, which is the intended first-registration path.
    supplied = "https://github.com/atlanhq/atlan-openapi-app"
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    app.install(_install_args(repo_url=supplied))
    assert transport.body_for("/marketplace/publish")["repo"] == supplied


def test_cicd_managed_rejection_is_recognised_and_explained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    detail = (
        "GM returned 409 creating version: This app's versions are managed by "
        "CI/CD. Edit atlan.yaml in the app's repo and merge it."
    )
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({})),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    Response(status=400, body={"detail": detail}),
                ),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="source_repo on file"):
        app.install(_install_args())


# ── LM's real /apps/{id}/info shape ──────────────────────────────────────────
# LM returns {app_id, catalog, installed}, where `installed` is an InstalledApp
# carrying `version_text` (atlan-local-marketplace-app,
# tenant_apps_manager/models/service.py). Neither that nest nor that key was in
# the original guess-list, so the installed-version read never worked — it always
# returned "", which is indistinguishable from "not installed" and therefore read
# as a successful no-op rather than a broken check.


def _lm_info(
    version_text: str, catalog: dict[str, object] | None = None
) -> dict[str, object]:
    """The real envelope, so these tests pin the shipping contract."""
    return {
        "app_id": _APP_ID,
        "catalog": catalog if catalog is not None else {"name": "openapi"},
        "installed": {
            "app_id": _APP_ID,
            "version_id": "01930000-0000-7000-8000-000000000000",
            "version_text": version_text,
            "installed_at": "2026-08-06T00:00:00Z",
            "last_modified_on": "2026-08-06T00:00:00Z",
            "deployment_name": "atlan",
        },
    }


def test_installed_version_read_from_lm_envelope() -> None:
    assert app._extract_version(_lm_info("1.2.3")) == "1.2.3"


def test_installed_nest_wins_over_a_catalog_version() -> None:
    """`installed` must be preferred over the sibling `catalog` block.

    `catalog` describes the app in general; a top-level-or-catalog-first search
    would report a catalogue version as what the tenant is running, and the
    version check would then pass against the wrong thing — the precise failure
    this whole change exists to prevent.
    """
    info = _lm_info("1.2.3", catalog={"name": "openapi", "version": "9.9.9"})
    assert app._extract_version(info) == "1.2.3"


def test_absent_install_block_reads_as_not_installed() -> None:
    assert (
        app._extract_version({"app_id": _APP_ID, "catalog": {}, "installed": None})
        == ""
    )


def test_converge_uses_the_real_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    # End-to-end through install(): the no-op path must trigger off the shape LM
    # actually returns, not just off a flat {"version": ...}.
    transport = _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok(_lm_info(_VERSION)))]),
    )
    outcome = app.install(_install_args())
    assert outcome.skipped is True
    assert transport.paths("POST") == []


# ── repo is mandatory, and must be the app's own ──────────────────────────────


def test_publish_without_any_repo_is_refused_before_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # GM would reject it anyway; failing here says why, and names --repo-url.
    _wire(monkeypatch, StubTransport(routes=[StubRoute("GET", "/info", _ok({}))]))
    with pytest.raises(app.TenantAppError, match="--repo-url"):
        app.install(_install_args(repo_url=""))


@pytest.mark.parametrize(
    "image, expected",
    [
        (
            "ghcr.io/atlanhq/atlan-openapi-app:sdr-test-abc12345",
            "https://github.com/atlanhq/atlan-openapi-app",
        ),
        (
            "ghcr.io/atlanhq/atlan-mysql-app:main-1234567",
            "https://github.com/atlanhq/atlan-mysql-app",
        ),
        (
            "ghcr.io/atlanhq/atlan-openapi-app@sha256:" + "0" * 64,
            "https://github.com/atlanhq/atlan-openapi-app",
        ),
        # No registry host -> cannot infer; must not guess.
        ("atlan-openapi-app:tag", ""),
        ("", ""),
    ],
)
def test_repo_inferred_from_image(image: str, expected: str) -> None:
    assert app._repo_from_image(image) == expected


@pytest.mark.parametrize(
    "image, expected",
    [
        ("ghcr.io/atlanhq/atlan-openapi-app:tag", True),
        # An explicit port is still a GHCR reference — the spelling that must
        # not slip past the fail-closed guard into the warn-only path.
        ("ghcr.io:443/atlanhq/atlan-openapi-app:tag", True),
        ("GHCR.IO/atlanhq/atlan-openapi-app:tag", True),
        ("ghcr.io/atlanhq/atlan-openapi-app@sha256:" + "0" * 64, True),
        ("123456789012.dkr.ecr.us-east-1.amazonaws.com/atlanhq/app:tag", False),
        # ghcr.io in the path is not ghcr.io in the registry seat.
        ("myregistry.com/ghcr.io/app:tag", False),
        ("atlan-openapi-app:tag", False),
        ("", False),
    ],
)
def test_ghcr_image_classification(image: str, expected: bool) -> None:
    assert app._is_ghcr_image(image) is expected


def test_ghcr_repo_image_mismatch_fails_closed_before_publishing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ghcr.io image whose implied repo disagrees with --repo-url is a wrong
    repo, not a legitimate exception — image name == repo name holds on GHCR, so
    the publish (which would repoint the app's provenance) must never happen.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok({}))]),
    )
    with pytest.raises(
        app.TenantAppError, match="does not match the repo implied by the image"
    ):
        app.install(
            _install_args(repo_url="https://github.com/atlanhq/application-sdk")
        )
    assert transport.paths("POST") == []


def test_ghcr_image_with_an_explicit_port_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ghcr.io:443/...`` is the same registry as ``ghcr.io/...`` — the exact
    spelling that used to fall through to warn-only and let a wrong same-org
    repo publish. The port must not turn the guard off.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok({}))]),
    )
    with pytest.raises(
        app.TenantAppError, match="does not match the repo implied by the image"
    ):
        app.install(
            _install_args(
                image="ghcr.io:443/atlanhq/atlan-openapi-app:tag",
                repo_url="https://github.com/atlanhq/application-sdk",
            )
        )
    assert transport.paths("POST") == []


def test_non_ghcr_repo_image_mismatch_warns_but_proceeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Off GHCR the image-name == repo-name convention is not guaranteed, so a
    disagreement stays warn-only: a legitimate exception must still be able to
    publish, and the caller's value is what gets sent.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok(_lm_info(_VERSION))),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
        ),
    )
    app.install(
        _install_args(
            image=(
                "123456789012.dkr.ecr.us-east-1.amazonaws.com"
                "/atlanhq/atlan-openapi-app:tag"
            ),
            repo_url="https://github.com/atlanhq/application-sdk",
        )
    )
    out = capsys.readouterr().out
    assert (
        "::warning::" in out and "does not match the repo implied by the image" in out
    )
    assert (
        transport.body_for("/marketplace/publish")["repo"]
        == "https://github.com/atlanhq/application-sdk"
    )


# ── LM answers 200 with an error envelope ────────────────────────────────────
# POST .../install returns HTTP 200 carrying {status, status_code, message} for
# its two non-deploying outcomes, so response.ok alone reads a 404 as success.
# LM's snapshot also lags a fresh publish by up to ~5 min, which is why the
# install is retried rather than failed on first miss.


def _install_reply(status: str, code: int, message: str) -> Response:
    return Response(
        status=200, body={"status": status, "status_code": code, "message": message}
    )


_NOT_FOUND = _install_reply(
    "error", 404, "App with ID '019d1f6b-6fea-7db3-96d8-e61e159d0351' not found: x"
)


def _publish_then(*install_replies: Response) -> StubTransport:
    """Transport that gets as far as the install, then serves the given replies."""
    routes = [
        StubRoute("GET", "/info", _ok({})),
        StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
    ]
    routes += [StubRoute("POST", "/install", r) for r in install_replies]
    routes += [
        StubRoute("GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})),
        StubRoute("GET", "/info", _ok(_lm_info(_VERSION))),
    ]
    return StubTransport(
        routes=routes,
        sticky=[StubRoute("GET", "/releases/", Response(status=404, body={}))],
    )


def test_http_200_with_an_error_envelope_is_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The bug this guards: response.ok is True here. Only the in-body status_code
    # says it failed.
    _wire(monkeypatch, _publish_then(_NOT_FOUND))
    with pytest.raises(app.TenantAppError, match="404"):
        app.install(_install_args(install_retry_seconds=0))


def test_install_retries_while_lm_catalog_catches_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh publish is not immediately installable; the retry covers the lag."""
    transport = _wire(
        monkeypatch,
        _publish_then(_NOT_FOUND, _NOT_FOUND, _ok({"deployment_id": "d1"})),
    )
    outcome = app.install(_install_args(install_retry_seconds=600))
    assert outcome.deployment_id == "d1"
    assert len([p for p in transport.paths("POST") if "/install" in p]) == 3


def test_retry_budget_is_respected_and_the_error_explains_the_lag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(monkeypatch, _publish_then(_NOT_FOUND))
    with pytest.raises(app.TenantAppError) as excinfo:
        app.install(_install_args(install_retry_seconds=0))
    assert "snapshot" in str(excinfo.value) and "--install-retry-seconds" in str(
        excinfo.value
    )


def test_install_retries_a_transient_5xx_from_the_marketplace_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LM failing to answer is not LM saying no; the budget covers both shapes.

    Both shapes appear here: a bare 502 from Heracles (no envelope, so the HTTP
    status is all there is) and LM's own 500 inside an HTTP 200 envelope. That
    envelope is what an e2e leg actually died on while the tenant's control
    plane was rolling — one attempt, no retry (FND-2429).
    """
    transport = _wire(
        monkeypatch,
        _publish_then(
            Response(status=502, body={}),
            _install_reply("error", 500, "Internal server error"),
            _ok({"deployment_id": "d1"}),
        ),
    )
    outcome = app.install(_install_args(install_retry_seconds=600))
    assert outcome.deployment_id == "d1"
    assert len([p for p in transport.paths("POST") if "/install" in p]) == 3


def test_a_spent_budget_on_a_transient_5xx_names_the_shared_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The hint decides where an operator looks next, and for this shape that is
    # the marketplace service, not the app under test.
    _wire(monkeypatch, _publish_then(_install_reply("error", 500, "Internal error")))
    with pytest.raises(app.TenantAppError) as excinfo:
        app.install(_install_args(install_retry_seconds=0))
    message = str(excinfo.value)
    assert "shared across the whole e2e fan-out" in message
    assert "not an app change to fix" in message


def test_an_install_credential_rejection_stays_fatal_on_the_first_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A credential does not come good on a retry, so spending 600s on it only
    # buries the one error worth reading — the same split _publish draws.
    transport = _wire(
        monkeypatch, _publish_then(_install_reply("error", 401, "Unauthorized"))
    )
    with pytest.raises(app.TenantAppError, match="401"):
        app.install(_install_args(install_retry_seconds=600))
    assert len([p for p in transport.paths("POST") if "/install" in p]) == 1


def test_already_installed_is_a_no_op_not_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # LM starts no deployment in this case, so there is nothing to poll; the
    # version read-back is what decides success.
    transport = _wire(
        monkeypatch,
        _publish_then(_install_reply("success", 200, "App already installed")),
    )
    outcome = app.install(_install_args())
    assert outcome.deployment_id == ""
    assert outcome.installed_version == _VERSION
    assert not any("/deployments/" in p for p in transport.paths("GET"))


def test_success_without_a_deployment_id_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Not "already installed", not an error, but nothing to poll either — that is
    # unexplained, and must not read as a completed install.
    _wire(monkeypatch, _publish_then(_install_reply("success", 200, "queued")))
    with pytest.raises(app.TenantAppError, match="no deployment_id"):
        app.install(_install_args())


@pytest.mark.parametrize(
    "code, message, expected_not_found",
    [
        (404, "App with ID 'x' not found: y", True),
        (200, "App with ID 'x' not found: y", True),
        (500, "internal error", False),
        (200, "App already installed", False),
    ],
)
def test_not_found_detection(code: int, message: str, expected_not_found: bool) -> None:
    reply = app._InstallReply.parse(_install_reply("error", code, message))
    assert reply.not_found is expected_not_found


# ── Version extraction across LM shapes ──────────────────────────────────────


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"version": "a"}, "a"),
        ({"installed_version": "b"}, "b"),
        ({"app_version": "c"}, "c"),
        ({"current_version": "d"}, "d"),
        ({"install": {"version": "e"}}, "e"),
        ({"deployment": {"installed_version": "f"}}, "f"),
        ({}, ""),
        ({"version": "   "}, ""),
        ({"version": 3}, ""),
    ],
)
def test_version_extraction(payload: dict[str, object], expected: str) -> None:
    assert app._extract_version(payload) == expected


def test_version_extraction_degrades_on_a_self_referential_payload() -> None:
    """``data`` is exactly the key a JSON wrapper envelope uses for self-similar
    nesting, so the walk must be depth-bounded: a cyclic payload reads as "not
    installed" ("") rather than crashing the step with a RecursionError.
    """
    payload: dict[str, object] = {"app_id": _APP_ID}
    payload["data"] = payload
    assert app._extract_version(payload) == ""


def test_version_extraction_reads_a_version_within_the_depth_bound() -> None:
    """The bound must not throw away a findable version: nests are searched at
    every level up to it."""
    payload: dict[str, object] = {"data": None}
    inner = payload
    for _ in range(app._WALK_MAX_DEPTH - 1):
        nested: dict[str, object] = {}
        inner["data"] = nested
        inner = nested
    inner["version"] = "1.2.3"
    assert app._extract_version(payload) == "1.2.3"


def test_registered_source_repo_degrades_on_a_self_referential_payload() -> None:
    """Same bound on the repo walk: a cyclic ``data`` envelope reads as "no
    registered repo" ("") instead of a RecursionError."""
    info: dict[str, object] = {"app_id": _APP_ID}
    info["data"] = info
    assert app._registered_source_repo(info) == ""


# ── Outputs ──────────────────────────────────────────────────────────────────


def test_outputs_are_written_to_github_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(target))
    _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok({"version": _VERSION}))]),
    )

    assert (
        app.main(
            [
                "verify",
                "--base-url",
                _TENANT,
                "--app-id",
                _APP_ID,
                "--expected",
                _VERSION,
            ]
        )
        == 0
    )
    assert f"installed_version={_VERSION}" in target.read_text()


def test_main_returns_1_and_annotates_on_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[StubRoute("GET", "/info", _ok({"version": "sdr-test-old"}))]
        ),
    )
    assert (
        app.main(
            [
                "verify",
                "--base-url",
                _TENANT,
                "--app-id",
                _APP_ID,
                "--expected",
                _VERSION,
            ]
        )
        == 1
    )
    assert "::error::" in capsys.readouterr().err


def test_transport_failure_surfaces_as_an_error_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _boom(*_a: object, **_k: object) -> Response:
        raise TenantApiError("could not reach tenant")

    monkeypatch.setattr(TenantClient, "request", _boom)
    assert (
        app.main(
            [
                "verify",
                "--base-url",
                _TENANT,
                "--app-id",
                _APP_ID,
                "--expected",
                _VERSION,
            ]
        )
        == 1
    )
    assert "could not reach tenant" in capsys.readouterr().err


# ── Driver-side input validation ─────────────────────────────────────────────
#
# app_id is a free-text workflow input that lands in a request path, and the
# base URL takes the OAuth secret — both are validated before any API call.


def test_install_rejects_a_malformed_app_id_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(monkeypatch, StubTransport(routes=[]))
    with pytest.raises(TenantApiError, match="invalid app_id"):
        app.install(_install_args(app_id="../../admin"))
    assert transport.calls == [], "no tenant call may leave before validation"


def test_verify_rejects_a_plaintext_base_url_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(monkeypatch, StubTransport(routes=[]))
    with pytest.raises(TenantApiError, match="invalid tenant base URL"):
        app.verify(
            argparse.Namespace(base_url="http://x", app_id=_APP_ID, expected="1")
        )
    assert transport.calls == []


# ── Error-body rendering ─────────────────────────────────────────────────────


def test_render_body_truncates_a_verbose_error_page() -> None:
    body = "x" * 10000
    rendered = app._render_body(body)
    assert len(rendered) <= app._ERROR_BODY_CHARS + len("…(truncated)")
    assert rendered.endswith("…(truncated)")


def test_render_body_leaves_a_short_body_intact() -> None:
    assert app._render_body({"error": "nope"}) == repr({"error": "nope"})


def test_publish_error_body_is_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/publish", Response(500, "y" * 10000)),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.install(_install_args())
    assert len(str(excinfo.value)) < 5000


# ── Tenant-ID scoping ────────────────────────────────────────────────────────


def test_install_refuses_a_hostname_as_the_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail before publishing, not after the install cannot find the version.

    A hostname in `allowed_tenants` publishes successfully and produces a release
    visible to no tenant, so the symptom appears one call later as "version not
    found" — with the tenant's real versions listed, which reads like a lag rather
    than a scoping mistake. Three live runs were spent on that.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok({}))]),
    )
    with pytest.raises(TenantApiError, match="hostname"):
        app.install(_install_args(tenant="e2e-azure-main.atlan.com"))
    assert not any("/marketplace/publish" in p for p in transport.paths("POST")), (
        "the bad tenant id must be caught BEFORE the publish, or it leaves a "
        "release behind that is visible to nobody"
    )


# ── Failure diagnostics ──────────────────────────────────────────────────────
# The previous implementation printed `json.dumps(payload, sort_keys=True)[:8000]`,
# which sorts `pod_describe` ahead of `pod_events` — so the cut landed before the
# events on every failure, and the events are the one section that names an
# image-pull problem. Three FND-31 live runs were misdiagnosed behind that
# truncation, so the ordering, the budget's visibility and the events fallback are
# asserted rather than assumed.


_EVENTS_TEXT = (
    "LAST SEEN   TYPE      REASON   OBJECT          MESSAGE\n"
    "30s         Warning   Failed   pod/openapi-0   Failed to pull image "
    '"ghcr.io/atlanhq/atlan-openapi-app:sdr-test-abc12345": no matching manifest '
    "for linux/arm64 in the manifest list entries"
)


def _snapshot_response(**fields: str) -> Response:
    """LM's /failure shape: the snapshot nested under `snapshot`."""
    return _ok({"app_id": _APP_ID, "deployment_id": "dep-1", "snapshot": fields})


def _dump(monkeypatch: pytest.MonkeyPatch, *routes: StubRoute) -> StubTransport:
    transport = _wire(monkeypatch, StubTransport(routes=list(routes)))
    app._dump_failure(TenantClient(base_url=_TENANT, bearer="t"), _APP_ID)
    return transport


def test_pod_events_are_printed_before_pod_describe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _dump(
        monkeypatch,
        StubRoute(
            "GET",
            "/failure",
            _snapshot_response(
                failure_reason="HelmRelease not ready",
                pod_events=_EVENTS_TEXT,
                pod_describe="Name: openapi-0\n" + "detail\n" * 50,
            ),
        ),
        StubRoute("GET", "/events", _ok({"events": ""})),
    )
    out = capsys.readouterr().out
    assert out.index("--- pod_events") < out.index("--- pod_describe"), (
        "pod_describe must not precede pod_events: with a budget in play, "
        "whichever comes first is what survives, and the events are the section "
        "that names an unpullable image"
    )
    assert "no matching manifest for linux/arm64" in out


def test_the_platform_mismatch_names_its_cause(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _dump(
        monkeypatch,
        StubRoute("GET", "/failure", Response(404, {"detail": "none"})),
        StubRoute("GET", "/events", _ok({"events": _EVENTS_TEXT})),
    )
    out = capsys.readouterr().out
    assert "::error::" in out and "multi-arch" in out
    assert "platforms" in out, "the hint must name the input that fixes it"


def test_no_platform_hint_on_an_unrelated_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _dump(
        monkeypatch,
        StubRoute(
            "GET",
            "/failure",
            _snapshot_response(
                failure_reason="CrashLoopBackOff",
                pod_logs="Traceback...\nKeyError: 'credential_guid'",
            ),
        ),
        StubRoute("GET", "/events", _ok({"events": "nothing to report"})),
    )
    out = capsys.readouterr().out
    assert "multi-arch" not in out, (
        "a hint that fires on every failure is noise; it must key on the "
        "registry's own wording"
    )
    assert "KeyError: 'credential_guid'" in out


def test_live_events_are_read_when_no_snapshot_was_captured(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A timeout leaves no snapshot, which is when diagnostics matter most."""
    transport = _dump(
        monkeypatch,
        StubRoute("GET", "/failure", Response(404, {"detail": "no snapshot"})),
        StubRoute("GET", "/events", _ok({"events": _EVENTS_TEXT})),
    )
    out = capsys.readouterr().out
    assert "live namespace events" in out
    assert "no matching manifest" in out
    assert any("/events" in path for path in transport.paths("GET"))


def test_diagnostics_never_mask_the_real_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both diagnostic routes failing must warn, not raise over the real cause."""

    def _boom(*_a: object, **_k: object) -> Response:
        raise TenantApiError("tenant unreachable")

    monkeypatch.setattr(TenantClient, "request", _boom)
    app._dump_failure(TenantClient(base_url=_TENANT, bearer="t"), _APP_ID)
    assert capsys.readouterr().out.count("::warning::") == 2


def test_an_unrecognised_snapshot_field_is_still_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The section list must not become a whitelist that hides new data."""
    _dump(
        monkeypatch,
        StubRoute(
            "GET",
            "/failure",
            _snapshot_response(
                failure_reason="nope", flux_suspend_reason="operator-suspended"
            ),
        ),
        StubRoute("GET", "/events", _ok({"events": ""})),
    )
    out = capsys.readouterr().out
    assert "flux_suspend_reason" in out and "operator-suspended" in out


def test_a_flat_snapshot_body_is_read_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """LM nests under `snapshot`; tolerate a flat body rather than printing nothing."""
    _dump(
        monkeypatch,
        StubRoute("GET", "/failure", _ok({"pod_events": _EVENTS_TEXT})),
        StubRoute("GET", "/events", _ok({"events": ""})),
    )
    assert "no matching manifest" in capsys.readouterr().out


def test_an_over_long_section_says_what_it_dropped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app._print_block("pod_logs", "\n".join(f"line {i}" for i in range(500)), 10)
    out = capsys.readouterr().out
    assert "showing tail 10 of 500 lines" in out, (
        "a silent cut is what hid the events for three runs; the budget must "
        "announce itself"
    )
    assert "line 499" in out and "line 0\n" not in out


def test_a_section_within_budget_is_printed_whole(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app._print_block("pod_events", "a\nb\nc", 10)
    out = capsys.readouterr().out
    assert "showing" not in out
    assert out.splitlines()[1:] == ["a", "b", "c"]


def test_an_empty_section_prints_no_header(capsys: pytest.CaptureFixture[str]) -> None:
    app._print_block("pod_logs", "   \n\n", 10)
    assert capsys.readouterr().out == ""


# ── Whose pod is actually failing ────────────────────────────────────────────
# LM's health check is namespace-scoped: it reports "Pods failed in namespace
# <ns>: <pod>" for ANY unhealthy pod in the app's namespace, so an orphan left by
# an earlier version fails every later install to that tenant. Observed on the
# first green multi-arch install — our pods pulled the image in 12.4s and were
# scaled to zero by KEDA, while a pod from an earlier attempt sat in
# ImagePullBackOff on a different tag (x1048 over 3h59m) and took the verdict with
# it.
#
# The direction that matters is the SAFE one: our own image among the failures, or
# a read-back that disagrees, must still fail. The override is narrow.

_ORPHAN = "ghcr.io/atlanhq/atlan-openapi-app:sdr-test-1c232889"
_ORPHAN_EVENTS = (
    f'9s Normal BackOff pod/openapi-d4849884b-7cwdp Back-off pulling image "{_ORPHAN}"\n'
    f"20s Warning Failed pod/openapi-d4849884b-7cwdp Error: ImagePullBackOff\n"
    f'75s Normal Pulled pod/openapi-worker-abc Successfully pulled image "{_IMAGE}" in 12.4s'
)


def test_a_successfully_pulled_image_is_not_read_as_failing() -> None:
    """The inverting mistake: our image appears in the same event stream.

    It is there on a `Successfully pulled` line. Counting that as a failure would
    make every namespace look like ours is broken, which turns the override off
    exactly when it is needed.
    """
    assert app.failing_images(_ORPHAN_EVENTS) == [_ORPHAN]
    assert app.foreign_failure(_ORPHAN_EVENTS, _IMAGE) == [_ORPHAN]


def test_our_own_image_failing_is_never_foreign() -> None:
    events = f'Failed to pull image "{_IMAGE}": manifest unknown'
    assert app.foreign_failure(events, _IMAGE) == [], (
        "when our own image is among the failures the verdict IS about us, and "
        "downgrading it would turn a real broken install into a green run"
    )


_DIGEST = "sha256:" + "a1" * 32


def test_our_image_failing_by_digest_is_never_foreign() -> None:
    """Kubelet can report the failure pinned while --image arrives as a tag.

    Exact string equality reads that as foreign — the one misread this override
    must never make, since it turns a broken install of OUR image green.
    """
    repo = _IMAGE.rpartition(":")[0]
    for pinned in (f"{repo}@{_DIGEST}", f"{_IMAGE}@{_DIGEST}"):
        events = f'Failed to pull image "{pinned}": manifest unknown'
        assert app.foreign_failure(events, _IMAGE) == []


def test_our_image_failing_by_tag_is_never_foreign_when_we_pass_a_digest() -> None:
    """The same ambiguity, mirrored: we hand over a digest, kubelet names the tag."""
    repo, _, tag = _IMAGE.rpartition(":")
    ours = f"{repo}@{_DIGEST}"
    events = f'Back-off pulling image "{repo}:{tag}"'
    assert app.foreign_failure(events, ours) == []


def test_a_mix_of_our_digest_and_an_orphan_is_never_foreign() -> None:
    """One ambiguous own failure keeps the whole verdict ours, orphans or not."""
    repo = _IMAGE.rpartition(":")[0]
    events = (
        f'Back-off pulling image "{_ORPHAN}"\n'
        f'Failed to pull image "{repo}@{_DIGEST}": manifest unknown'
    )
    assert app.foreign_failure(events, _IMAGE) == []


def test_another_tag_of_our_own_repository_is_foreign() -> None:
    """The override's whole point is distinguishing tags of the SAME repository."""
    other_tag = _IMAGE.rpartition(":")[0] + ":sdr-test-older999"
    events = f'Back-off pulling image "{other_tag}"'
    assert app.foreign_failure(events, _IMAGE) == [other_tag]


def test_image_repository_identity() -> None:
    repo = _IMAGE.rpartition(":")[0]
    assert app._image_repository(_IMAGE) == repo
    assert app._image_repository(f"{repo}@{_DIGEST}") == repo
    assert app._image_repository(f"{_IMAGE}@{_DIGEST}") == repo
    # An untagged reference must not lose its final segment to the tag rule.
    assert app._image_repository(repo) == repo


def test_image_tag_extraction() -> None:
    repo, _, tag = _IMAGE.rpartition(":")
    assert app._image_tag(_IMAGE) == tag
    assert app._image_tag(f"{_IMAGE}@{_DIGEST}") == tag
    # A colon-free or digest-only reference has NO tag — rpartition on one hands
    # back the whole string, which must not be read as a tag.
    assert app._image_tag(repo) == ""
    assert app._image_tag(f"{repo}@{_DIGEST}") == ""


def test_a_registry_port_is_never_read_as_a_tag() -> None:
    """``ghcr.io:5000/org/repo`` carries its colon left of the final slash.

    Reading that port colon as the tag separator parses the repository as bare
    ``ghcr.io`` — which compares unequal to our own ported reference and reads
    OUR failing image as foreign, the one misread the override must never make.
    """
    ported = "ghcr.io:5000/atlanhq/atlan-openapi-app"
    assert app._image_repository(f"{ported}:sdr-test-abc123") == ported
    assert app._image_repository(f"{ported}@{_DIGEST}") == ported
    assert app._image_repository(f"{ported}:sdr-test-abc123@{_DIGEST}") == ported
    assert app._image_repository(ported) == ported
    assert app._image_tag(f"{ported}:sdr-test-abc123") == "sdr-test-abc123"
    assert app._image_tag(f"{ported}@{_DIGEST}") == ""
    assert app._image_tag(f"{ported}:sdr-test-abc123@{_DIGEST}") == "sdr-test-abc123"
    assert app._image_tag(ported) == ""


def test_our_ported_image_failing_by_digest_is_never_foreign() -> None:
    """The ported-registry misread, end to end: tag-form --image, digest-form failure."""
    ported = "ghcr.io:5000/atlanhq/atlan-openapi-app"
    events = f'Failed to pull image "{ported}@{_DIGEST}": manifest unknown'
    assert app.foreign_failure(events, f"{ported}:sdr-test-abc123") == []


def test_a_mix_of_ours_and_an_orphan_is_never_foreign() -> None:
    events = (
        f'Back-off pulling image "{_ORPHAN}"\n'
        f'Failed to pull image "{_IMAGE}": manifest unknown'
    )
    assert app.foreign_failure(events, _IMAGE) == []


def test_unreadable_diagnostics_are_never_foreign() -> None:
    # Nothing identifiable failing means no evidence to override LM with.
    for text in ("", "deployment failed", "Pods failed in namespace openapi-app"):
        assert app.foreign_failure(text, _IMAGE) == []


def test_an_orphan_failure_passes_when_the_readback_agrees(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The workaround, and it still rests on direct evidence."""
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET",
                    "/deployments/",
                    _ok(
                        {
                            "deployment_status": "FAILED",
                            "message": "Pods failed in namespace openapi-app: openapi-d4849884b-7cwdp",
                        }
                    ),
                ),
                StubRoute("GET", "/failure", Response(404, {})),
                StubRoute("GET", "/events", _ok({"events": _ORPHAN_EVENTS})),
                # The authority: the tenant really does serve what we installed.
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(404, {}))],
        ),
    )
    outcome = app.install(_install_args())
    assert outcome.installed_version == _VERSION
    out = capsys.readouterr().out
    # The orphan must be named on the WARNING line itself: `_ORPHAN` also shows
    # up in the echoed diagnostic events, so a whole-output `in` check passes
    # even if the ::warning:: never mentioned the foreign image.
    assert any("::warning::" in line and _ORPHAN in line for line in out.splitlines())
    assert "cleaned up" in out, (
        "a tolerated orphan must still be reported — it fails this check on "
        "every future install until someone deletes it"
    )


def test_an_orphan_failure_still_fails_when_the_readback_disagrees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The override moves the decision to the read-back; it does not skip it."""
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute("GET", "/deployments/", _ok({"deployment_status": "FAILED"})),
                StubRoute("GET", "/failure", Response(404, {})),
                StubRoute("GET", "/events", _ok({"events": _ORPHAN_EVENTS})),
                # Tenant still on the old version: the install did NOT take.
                StubRoute("GET", "/info", _ok({"version": "older"})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(404, {}))],
        ),
    )
    with pytest.raises(app.TenantAppError, match="cannot be confirmed"):
        app.install(_install_args())


def test_a_timeout_is_never_downgraded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only LM's FAILED verdict is namespace-scoped. A timeout is our problem.

    `DeploymentFailed` exists to keep these apart: catching the base error here
    would let an accepted-but-never-reconciled deploy pass whenever the namespace
    happened to contain an orphan.
    """
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
            ],
            sticky=[
                StubRoute("GET", "/releases/", Response(404, {})),
                StubRoute("GET", "/failure", Response(404, {})),
                StubRoute("GET", "/events", _ok({"events": _ORPHAN_EVENTS})),
            ],
        ),
    )
    with pytest.raises(app.TenantAppError, match="terminal state"):
        app.install(_install_args(timeout_seconds=0))


def test_deployment_failed_is_a_tenant_app_error() -> None:
    # Callers catching TenantAppError (main(), the workflows) must keep working.
    assert issubclass(app.DeploymentFailed, app.TenantAppError)


# ── Benign pod churn is not an install failure (FND-831) ─────────────────────
# LM's health check is namespace-scoped AND its verdict is an instant: any pod
# unhealthy at that moment reds the install, including one the platform itself
# deleted on purpose. The first install onto a fresh GCP tenant failed in 45s
# exactly that way — KEDA scaled the server deployment to zero while the
# platform's `atlan-env-seeder` init container was still blocked on a Vault
# secret whose name encodes the namespace and had not synced yet, so the pod was
# SIGKILLed mid-init and left phase Failed. The workers recovered; the app was
# fine.
#
# `foreign_failure` could not catch it: it reads pull-failure lines only, and
# this run had none (`Normal Pulled`). So the tolerance below is by container
# ownership and reason, and every clause has to name something positively — LM's
# verdict stays authoritative by default in both directions that matter.


@dataclass(frozen=True)
class _Container:
    """One container block of `kubectl describe pod`, rendered at real indents.

    The indentation IS the schema the parser reads — container names at two
    spaces, fields at four, sub-fields at six — so the fixtures render it rather
    than hand the parser a shape kubectl never emits.
    """

    name: str
    image: str
    state: str = "Running"
    reason: str = ""
    exit_code: str = ""
    last_state: str = ""
    last_reason: str = ""
    last_exit_code: str = ""
    ready: bool = True

    def render(self) -> str:
        lines = [
            f"  {self.name}:",
            "    Container ID:   containerd://c0ffee",
            f"    Image:          {self.image}",
            # Present in real output and a trap: `Image ID:` must not be read as
            # `Image:`, or every container looks digest-pinned.
            f"    Image ID:       {self.image}@sha256:{'ab' * 32}",
            f"    State:          {self.state}",
        ]
        if self.reason:
            lines.append(f"      Reason:       {self.reason}")
        if self.exit_code:
            lines.append(f"      Exit Code:    {self.exit_code}")
        if self.last_state:
            lines.append(f"    Last State:     {self.last_state}")
            if self.last_reason:
                lines.append(f"      Reason:       {self.last_reason}")
            if self.last_exit_code:
                lines.append(f"      Exit Code:    {self.last_exit_code}")
        lines.append(f"    Ready:          {self.ready}")
        lines.append("    Restart Count:  0")
        return "\n".join(lines)


def _describe_pod(
    name: str,
    *,
    status: str = "Running",
    reason: str = "",
    init: tuple[_Container, ...] = (),
    containers: tuple[_Container, ...] = (),
    padding: int = 0,
) -> str:
    """One `kubectl describe pod` block, optionally padded with tail detail.

    `padding` stands in for the volumes/tolerations/events bulk a real block ends
    with — the reason a budget shared across pods drops whichever pod comes
    first.
    """
    lines = [
        f"Name:             {name}",
        "Namespace:        openapi-app",
        f"Status:           {status}",
    ]
    if reason:
        lines.append(f"Reason:           {reason}")
    if init:
        lines.append("Init Containers:")
        lines.extend(c.render() for c in init)
    if containers:
        lines.append("Containers:")
        lines.extend(c.render() for c in containers)
    lines.extend(["Conditions:", "  Type           Status", "  Initialized    False"])
    lines.extend(f"  volume detail {i}" for i in range(padding))
    lines.extend(["Events:", "  <none>"])
    return "\n".join(lines) + "\n"


#: The platform's own init container. Its image is not ours, which is the whole
#: discriminator — no allowlist of platform container names to keep current.
_SEEDER_IMAGE = "ghcr.io/atlanhq/atlan-env-seeder:1.4.2"
_FAILED_POD = "openapi-server-6b9f7d4c8-x7d2k"
_HEALTHY_POD = "openapi-worker-7d5c9-aaaaa"

_KILLED_SEEDER = _Container(
    name="atlan-env-seeder",
    image=_SEEDER_IMAGE,
    state="Terminated",
    reason="Error",
    exit_code="137",
    ready=False,
)
_DONE_SEEDER = _Container(
    name="atlan-env-seeder",
    image=_SEEDER_IMAGE,
    state="Terminated",
    reason="Completed",
    exit_code="0",
)
_INITIALISING_APP = _Container(
    name="openapi-server",
    image=_IMAGE,
    state="Waiting",
    reason="PodInitializing",
    ready=False,
)
_RUNNING_APP = _Container(name="openapi-worker", image=_IMAGE)

#: The incident: a server pod SIGKILLed mid-init beside a worker that recovered.
_CHURN_DESCRIBE = _describe_pod(
    _FAILED_POD,
    status="Failed",
    init=(_KILLED_SEEDER,),
    containers=(_INITIALISING_APP,),
) + _describe_pod(_HEALTHY_POD, init=(_DONE_SEEDER,), containers=(_RUNNING_APP,))


def _churn_events(age: str = "21s", deleted: str = _FAILED_POD) -> str:
    """The events behind the incident, at a settable age.

    `age` is what the settle turns on: the same lines read again after the wait
    carry a bigger age, and anything still inside the window fired during it.
    """
    return (
        "LAST SEEN   TYPE      REASON     OBJECT   MESSAGE\n"
        f"{age}   Warning   Failed   pod/{_FAILED_POD}   "
        'Error: secret "vault-app-creds-x" not found\n'
        f"{age}   Normal    KEDAScaleTargetDeactivated   "
        "scaledobject/openapi-server-scale   Deactivated apps/v1.Deployment "
        "openapi-app/openapi-server\n"
        f"{age}   Normal    SuccessfulDelete   "
        f"replicaset/openapi-server-6b9f7d4c8   Deleted pod: {deleted}\n"
    )


# ── Reading `kubectl describe pod` ───────────────────────────────────────────


def test_describe_is_parsed_into_pods_and_containers() -> None:
    pods = app.parse_pod_describe(_CHURN_DESCRIBE)
    assert [p.name for p in pods] == [_FAILED_POD, _HEALTHY_POD]

    failed, healthy = pods
    assert failed.phase == "Failed"
    assert [(c.name, c.init) for c in failed.containers] == [
        ("atlan-env-seeder", True),
        ("openapi-server", False),
    ]
    seeder, server = failed.containers
    # The whole point of parsing: which container, running which image.
    assert seeder.image == _SEEDER_IMAGE
    assert (seeder.state, seeder.reason, seeder.exit_code) == (
        "Terminated",
        "Error",
        "137",
    )
    assert server.image == _IMAGE, (
        "`Image ID:` must not be read as `Image:` — every container would look "
        "digest-pinned and the ownership compare would stop discriminating"
    )
    assert app._pod_is_unhealthy(failed) and not app._pod_is_unhealthy(healthy)


def test_a_pod_level_reason_is_not_read_as_a_containers() -> None:
    """`Reason: Evicted` sits at column 0; a container's sits at six spaces."""
    pods = app.parse_pod_describe(
        _describe_pod(
            _FAILED_POD,
            status="Failed",
            reason="Evicted",
            containers=(
                _Container(
                    name="openapi-server",
                    image=_IMAGE,
                    state="Terminated",
                    reason="Error",
                    exit_code="1",
                    ready=False,
                ),
            ),
        )
    )
    assert pods[0].reason == "Evicted"
    assert pods[0].containers[0].reason == "Error"


def test_last_state_subfields_are_not_attributed_to_the_current_state() -> None:
    """A restarted container carries two reasons and two exit codes.

    Merging them loses the OOM guard: a container Waiting in CrashLoopBackOff
    whose LAST state was OOMKilled must keep its 137 fatal.
    """
    container = _Container(
        name="openapi-server",
        image=_IMAGE,
        state="Waiting",
        reason="CrashLoopBackOff",
        last_state="Terminated",
        last_reason="OOMKilled",
        last_exit_code="137",
        ready=False,
    )
    parsed = app.parse_pod_describe(
        _describe_pod(_FAILED_POD, status="Failed", containers=(container,))
    )[0].containers[0]
    assert (parsed.state, parsed.reason, parsed.exit_code) == (
        "Waiting",
        "CrashLoopBackOff",
        "",
    )
    assert (parsed.last_state, parsed.last_reason, parsed.last_exit_code) == (
        "Terminated",
        "OOMKilled",
        "137",
    )


def test_text_before_the_first_pod_is_kept_not_dropped() -> None:
    """The renderer prints what it parses, so nothing may be lost in parsing."""
    pods = app.parse_pod_describe(
        "kubectl: warning about something\n" + _CHURN_DESCRIBE
    )
    assert [p.name for p in pods] == ["", _FAILED_POD, _HEALTHY_POD]
    assert "kubectl: warning" in "\n".join(pods[0].lines)
    assert not app._pod_is_unhealthy(pods[0])


def test_events_text_yields_no_containers() -> None:
    """The classifier is handed the WHOLE diagnostics blob, most of it events.

    Kept as an unnamed block rather than dropped — a section that vanishes from
    the dump is the failure mode this parser also exists to fix — but it must
    contribute no containers, or event text would start excusing things.
    """
    pods = app.parse_pod_describe(_churn_events())
    assert [p.name for p in pods] == [""]
    assert pods[0].containers == []


@pytest.mark.parametrize(
    "container,unhealthy",
    [
        (_RUNNING_APP, False),
        (_DONE_SEEDER, False),
        (_INITIALISING_APP, False),
        (_KILLED_SEEDER, True),
        (
            _Container(
                name="c",
                image=_IMAGE,
                state="Waiting",
                reason="ContainerCreating",
                ready=False,
            ),
            False,
        ),
        (
            _Container(
                name="c",
                image=_IMAGE,
                state="Waiting",
                reason="CreateContainerConfigError",
                ready=False,
            ),
            True,
        ),
        (
            _Container(
                name="c",
                image=_IMAGE,
                state="Terminated",
                reason="Completed",
                exit_code="1",
                ready=False,
            ),
            True,
        ),
        # Not-ready on its own is not a failure: with KEDA scale-to-zero an app's
        # steady state is no pods at all, and a finished init container is
        # terminated. A Ready assertion would be wrong at least as often as it
        # helped, which is why it is not the test.
        (_Container(name="c", image=_IMAGE, state="Running", ready=False), False),
    ],
)
def test_container_health(container: _Container, unhealthy: bool) -> None:
    parsed = app.parse_pod_describe(_describe_pod("p", containers=(container,)))[
        0
    ].containers[0]
    assert app._container_is_unhealthy(parsed) is unhealthy


# ── (1) Container ownership ──────────────────────────────────────────────────


def test_a_platform_injected_container_is_not_evidence_about_the_app() -> None:
    """The incident. The failing container is not running the image under test.

    Inverted rather than an allowlist of platform container names: the container
    under test is the one running the image we published, and every other
    container in the pod came from the platform's pod template. Nothing to keep
    current when the platform renames or adds one.
    """
    reason = app.benign_pod_failure(_CHURN_DESCRIBE + _churn_events(), _IMAGE)
    assert "atlan-env-seeder" in reason
    assert _SEEDER_IMAGE in reason
    assert app.foreign_failure(_CHURN_DESCRIBE + _churn_events(), _IMAGE) == [], (
        "no pull failure here (`Normal Pulled`), which is why the existing "
        "escape hatch could not catch this and this one had to exist"
    )


def test_an_unreadable_container_image_is_not_excused() -> None:
    """The misread that must never happen: "not ours, so ignore it".

    An absent `Image:` is not evidence the container belongs to the platform, so
    it falls through to the reason classifier instead of being waved past.
    """
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        containers=(
            _Container(
                name="openapi-server",
                image="",
                state="Terminated",
                reason="Error",
                exit_code="1",
                ready=False,
            ),
        ),
    )
    assert app.parse_pod_describe(describe)[0].containers[0].image == ""
    assert app.benign_pod_failure(describe, _IMAGE) == ""


def test_our_own_container_failing_is_never_benign() -> None:
    """A crash-looping app container is exactly what this check exists to catch."""
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        init=(_DONE_SEEDER,),
        containers=(
            _Container(
                name="openapi-server",
                image=_IMAGE,
                state="Waiting",
                reason="CrashLoopBackOff",
                last_state="Terminated",
                last_reason="Error",
                last_exit_code="1",
                ready=False,
            ),
        ),
    )
    assert app.benign_pod_failure(describe + _churn_events(), _IMAGE) == ""


def test_one_unexcused_container_makes_the_whole_verdict_fatal() -> None:
    """A real breakage usually sits ALONGSIDE benign churn, not instead of it."""
    broken = _describe_pod(
        "openapi-worker-broken",
        status="Failed",
        containers=(
            _Container(
                name="openapi-worker",
                image=_IMAGE,
                state="Waiting",
                reason="CrashLoopBackOff",
                ready=False,
            ),
        ),
    )
    assert (
        app.benign_pod_failure(_CHURN_DESCRIBE + broken + _churn_events(), _IMAGE) == ""
    )


def test_a_digest_pinned_app_container_is_still_ours() -> None:
    """The pod spec can name the image at a different resolution than --image.

    Reading that as a platform container would excuse a genuinely broken app —
    so the ownership test reuses the deliberately ours-biased image compare.
    """
    digest = f"{_IMAGE.rpartition(':')[0]}@sha256:{'a1' * 32}"
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        containers=(
            _Container(
                name="openapi-server",
                image=digest,
                state="Waiting",
                reason="CrashLoopBackOff",
                ready=False,
            ),
        ),
    )
    assert app._is_our_image(digest, _IMAGE)
    assert app.benign_pod_failure(describe, _IMAGE) == ""


# ── (3) The reason classifier ────────────────────────────────────────────────


def test_a_config_error_on_our_own_container_is_excused() -> None:
    """The kubelet could not assemble the container, so the image never ran.

    Same slow secret sync as the incident, landing on the app's own container
    rather than the platform's init container — the shape the window reopens in
    on the first install of each new app to a tenant.
    """
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        containers=(
            _Container(
                name="openapi-server",
                image=_IMAGE,
                state="Waiting",
                reason="CreateContainerConfigError",
                ready=False,
            ),
        ),
    )
    reason = app.benign_pod_failure(describe, _IMAGE)
    assert "createcontainerconfigerror" in reason.lower()


def _config_error_describe(reason: str, image: str = _IMAGE) -> str:
    return _describe_pod(
        _FAILED_POD,
        status="Failed",
        containers=(
            _Container(
                name="openapi-server",
                image=image,
                state="Waiting",
                reason=reason,
                ready=False,
            ),
        ),
    )


def test_plain_create_container_error_on_our_image_stays_fatal() -> None:
    """`CreateContainerError` is NOT `CreateContainerConfigError`.

    The kubelet sets `…ConfigError` while *generating* the config — a missing
    Secret or ConfigMap, the FND-831 shape — and plain `CreateContainerError`
    afterwards, when the CRI `CreateContainer` call fails: a bad security
    context, a volume or device the app's chart asked for, an image that cannot
    be instantiated. Those are app faults.

    Excusing it would reopen the hatch through the one gap the rest of it closes:
    a one-shot reason ages out of the settle window, and the version read-back
    confirms what was INSTALLED rather than that it runs (LM records the install,
    and with scale-to-zero "no running pod" looks normal), so prepare-tenant
    would go green on an app image that cannot start.
    """
    assert (
        app.benign_pod_failure(_config_error_describe("CreateContainerError"), _IMAGE)
        == ""
    )
    # The narrowing must not have cost us the reason it exists for.
    assert app.benign_pod_failure(
        _config_error_describe("CreateContainerConfigError"), _IMAGE
    )


def test_create_container_error_on_a_platform_container_is_still_excused() -> None:
    """The narrowing is about OUR container only.

    Rule (1) decides ownership before any reason is consulted, so a platform
    container failing this way is excused for the same reason it always was — the
    app can neither cause nor fix it. Over-correcting into "this reason is always
    fatal" would red a leg on a platform fault.
    """
    assert app.benign_pod_failure(
        _config_error_describe("CreateContainerError", image=_SEEDER_IMAGE), _IMAGE
    )


def test_an_unexcused_reason_stays_fatal_through_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end, because the unit answer is only half the guard.

    `benign_pod_failure` returning "" has to reach a raise rather than a quiet
    fall-through, and it must do so BEFORE the settle — an unrecognised reason
    never gets a window to age out of.
    """
    transport = _wire(
        monkeypatch,
        _churn_routes(
            describe=_config_error_describe("CreateContainerError"),
            settled_events=_churn_events(age="4m"),
        ),
    )
    with pytest.raises(app.DeploymentFailed):
        app.install(_install_args())
    assert sum("/events" in p for p in transport.paths("GET")) == 1, (
        "an unrecognised reason must not reach the settle: it is fatal either "
        "way, and a window it can age out of is a window it can pass through"
    )


def test_an_evicted_pod_is_excused() -> None:
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        reason="Evicted",
        containers=(
            _Container(
                name="openapi-server",
                image=_IMAGE,
                state="Terminated",
                reason="Error",
                exit_code="1",
                ready=False,
            ),
        ),
    )
    assert "Evicted" in app.benign_pod_failure(describe, _IMAGE)


def test_a_scale_down_kill_of_our_own_container_needs_the_events_to_name_it() -> None:
    """Exit 137 is ambiguous, so the excuse rests on named causal evidence.

    Both halves required: KEDA deactivating the ScaledObject, AND a delete event
    naming THIS pod. The second is what makes it causal rather than a timestamp
    correlation with whatever else the namespace was doing.
    """
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        containers=(
            _Container(
                name="openapi-server",
                image=_IMAGE,
                state="Terminated",
                reason="Error",
                exit_code="137",
                ready=False,
            ),
        ),
    )
    assert "SIGKILL" in app.benign_pod_failure(describe + _churn_events(), _IMAGE)
    # The delete names a DIFFERENT pod: no evidence about this one.
    assert (
        app.benign_pod_failure(
            describe + _churn_events(deleted="openapi-server-older-zzzzz"), _IMAGE
        )
        == ""
    )
    # KEDA never deactivated anything: a 137 with no scale-down behind it.
    assert app.benign_pod_failure(describe, _IMAGE) == ""


def test_an_oom_kill_stays_fatal_even_with_a_scale_down_in_the_events() -> None:
    """A genuine OOM exits 137 too, and says so.

    Excusing it would hide the one app-image failure this exit code is most
    likely to mean.
    """
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        containers=(
            _Container(
                name="openapi-server",
                image=_IMAGE,
                state="Waiting",
                reason="CrashLoopBackOff",
                last_state="Terminated",
                last_reason="OOMKilled",
                last_exit_code="137",
                ready=False,
            ),
        ),
    )
    assert app.benign_pod_failure(describe + _churn_events(), _IMAGE) == ""


def test_unreadable_diagnostics_are_never_benign() -> None:
    """No parsed unhealthy container is NOT evidence of health.

    The dangerous inversion: a 404 on the snapshot leaves the classifier with
    nothing to read, and "nothing unhealthy found" would then make every FAILED
    verdict tolerable.
    """
    for text in ("", "deployment failed", "Pods failed in namespace openapi-app"):
        assert app.benign_pod_failure(text, _IMAGE) == ""
    # A healthy-looking describe with no unhealthy container is the same case:
    # LM saw something we cannot, so its verdict stands.
    assert (
        app.benign_pod_failure(
            _describe_pod(
                _HEALTHY_POD, init=(_DONE_SEEDER,), containers=(_RUNNING_APP,)
            ),
            _IMAGE,
        )
        == ""
    )


# ── (2) Settling before honouring the verdict ────────────────────────────────


@pytest.mark.parametrize(
    "token,seconds",
    [
        ("9s", 9),
        # kubectl switches units at two minutes: seconds below it, minutes above.
        # The settle window sits near that flip, so both regimes have to parse or
        # the boundary silently loses resolution.
        ("95s", 95),
        ("2m", 120),
        ("2m1s", 121),
        ("5m1s", 301),
        ("3h59m", 14340),
        ("2d", 172800),
        # The header's first column is the TWO words `LAST SEEN`, so its leading
        # token is a word. Neither it nor an unaged row may read as young.
        ("LAST", None),
        ("SEEN", None),
        ("<unknown>", None),
        ("", None),
        ("pod/openapi-0", None),
    ],
)
def test_event_age_parsing(token: str, seconds: int | None) -> None:
    assert app._event_age_seconds(token) == seconds


def test_the_settle_window_is_what_tells_churn_from_a_stuck_platform() -> None:
    """The same lines, read twice: young means it failed again, old means quiet."""
    assert app.ongoing_failures(_churn_events(age="21s"), 90) != []
    assert app.ongoing_failures(_churn_events(age="2m21s"), 90) == []
    # The two-word header row carries no age and must never read as young.
    assert (
        app.ongoing_failures("LAST SEEN   TYPE      REASON   OBJECT   MESSAGE\n", 90)
        == []
    )
    # A Normal event inside the window is not a failure.
    assert (
        app.ongoing_failures(
            "3s   Normal   Pulled   pod/openapi-0   Successfully pulled image\n", 90
        )
        == []
    )


@pytest.mark.parametrize(
    "age,inside",
    [("89s", True), ("90s", False), ("91s", False), ("2m", False), ("2m1s", False)],
)
def test_the_window_boundary_is_exclusive_across_the_unit_flip(
    age: str, inside: bool
) -> None:
    """Which side of a 90s window each rendering falls on, pinned deliberately.

    Exactly-at-the-window counts as outside. That leniency is safe because the
    settle only ever gates a DOWNGRADE — an unrecognised reason never reaches
    this comparison at all — so erring outside hands the decision to the
    unconditional version read-back, while erring inside would red a healthy leg
    on a rounding.

    Both renderings are covered because kubectl's `duration.HumanDuration`
    branches on `seconds < 60*2`: the seconds form holds to 120s, so at the
    current 90s window `2m` and `2m1s` are outside-the-window cases rather than
    boundary ones. A settle raised past 120 makes them the common case; see
    `DEFAULT_SETTLE_SECONDS` for why that is worth knowing first.
    """
    events = f"{age}   Warning   Failed   pod/openapi-0   Error: something\n"
    assert bool(app.ongoing_failures(events, 90)) is inside


def test_a_repeating_warning_keeps_the_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """What makes the tolerance safe: a platform container that never recovers.

    Its `LAST SEEN` stays young because the event keeps re-firing, so the settle
    sees it and the verdict stands.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/events", _ok({"events": _churn_events(age="4s")}))
            ]
        ),
    )
    still = app._settle(TenantClient(base_url=_TENANT, bearer="t"), _APP_ID, 90)
    assert still and "vault-app-creds" in still[0]
    assert transport.paths("GET") == [app.APP_EVENTS_PATH.format(app_id=_APP_ID)], (
        "the settle must re-read the EVENTS: LM's deployment_status is a terminal "
        "record and its failure snapshot is frozen, so neither can say the "
        "namespace is well now"
    )


def test_an_unreadable_settle_read_honours_the_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read that failed is not a namespace that recovered."""
    _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/events", Response(503, {}))]),
    )
    still = app._settle(TenantClient(base_url=_TENANT, bearer="t"), _APP_ID, 90)
    assert still and "nothing could be established" in still[0]


# ── End to end through install() ─────────────────────────────────────────────


def _churn_routes(
    *,
    settled_events: str,
    installed: str = _VERSION,
    describe: str = _CHURN_DESCRIBE,
    snapshot_events: str | None = None,
    live_events: str | None = None,
) -> StubTransport:
    return StubTransport(
        routes=[
            StubRoute("GET", "/info", Response(404, {})),
            StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
            StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
            StubRoute(
                "GET",
                "/deployments/",
                _ok(
                    {
                        "deployment_status": "FAILED",
                        "message": (
                            f"Pods failed in namespace openapi-app: {_FAILED_POD}"
                        ),
                    }
                ),
            ),
            StubRoute(
                "GET",
                "/failure",
                _snapshot_response(
                    failure_reason="HelmRelease not ready",
                    pod_events=(
                        _churn_events() if snapshot_events is None else snapshot_events
                    ),
                    pod_describe=describe,
                ),
            ),
            # The live read inside _dump_failure, then the settle's re-read.
            StubRoute(
                "GET",
                "/events",
                _ok(
                    {"events": _churn_events() if live_events is None else live_events}
                ),
            ),
            StubRoute("GET", "/events", _ok({"events": settled_events})),
            StubRoute("GET", "/info", _ok({"version": installed})),
        ],
        sticky=[StubRoute("GET", "/releases/", Response(404, {}))],
    )


def test_benign_churn_passes_once_the_namespace_settles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The FND-831 run, end to end: 45s red becomes a warning and a green leg."""
    _wire(monkeypatch, _churn_routes(settled_events=_churn_events(age="4m")))
    outcome = app.install(_install_args())
    assert outcome.installed_version == _VERSION
    out = capsys.readouterr().out
    # On the ::warning:: line itself: `atlan-env-seeder` also appears in the
    # echoed describe, so a whole-output check would pass on a silent downgrade.
    assert any(
        "::warning::" in line and "atlan-env-seeder" in line
        for line in out.splitlines()
    )
    assert "not a clean bill of health" in out, (
        "the tolerance establishes that LM's verdict is not evidence either way, "
        "not that the app is well — a one-shot warning on a wedged pod ages out "
        "of the window too. Promise the stronger thing and the next change will "
        "be built on it"
    )


def test_only_the_settles_own_read_reaches_the_age_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The snapshot's `pod_events` must never be measured against the window.

    Its ages are relative to its own capture moment, not to now — measured 8s
    behind the live read on the FND-831 run, and unbounded in general — so the
    same lines would read as young forever and no install could ever settle.
    The two sections have identical shape, which makes that a one-line mistake.

    Here both the snapshot and the at-failure live read are 1s old while the
    settle's own re-read is quiet: only a leak from either could red this.
    """
    _wire(
        monkeypatch,
        _churn_routes(
            snapshot_events=_churn_events(age="1s"),
            live_events=_churn_events(age="1s"),
            settled_events=_churn_events(age="4m"),
        ),
    )
    assert app.install(_install_args()).installed_version == _VERSION


def test_churn_that_never_settles_still_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform container that genuinely never recovers.

    Same diagnostics, same excuse — and the verdict stands anyway, because the
    namespace is still warning after the wait. This is what makes rule (1) safe
    rather than a blanket "ignore init containers".
    """
    _wire(monkeypatch, _churn_routes(settled_events=_churn_events(age="6s")))
    with pytest.raises(app.DeploymentFailed, match="failed again within 90s"):
        app.install(_install_args())


def test_settling_does_not_replace_the_version_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Downgrading the verdict moves the decision to direct evidence, not past it."""
    _wire(
        monkeypatch,
        _churn_routes(settled_events=_churn_events(age="4m"), installed="older"),
    )
    with pytest.raises(app.TenantAppError, match="cannot be confirmed") as caught:
        app.install(_install_args())
    assert "benign pod churn" in str(caught.value), (
        "the read-back failure has to say the verdict was downgraded, or the "
        "reader chases a version mismatch with no idea a pod also died"
    )


def test_settle_seconds_zero_honours_every_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The off switch is safe by construction: no settle, no tolerance."""
    _wire(monkeypatch, _churn_routes(settled_events=_churn_events(age="4m")))
    with pytest.raises(app.DeploymentFailed):
        app.install(_install_args(settle_seconds=0))
    assert "--settle-seconds is 0" in capsys.readouterr().out


def test_the_orphan_path_is_unchanged_by_the_churn_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pull failure on a foreign image must not be routed through the settle.

    `foreign_failure` has positive evidence already and costs no wait, so it
    keeps precedence — and the churn path must not consume the settle's stubbed
    events read, which is what a wrong ordering would show up as.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute("GET", "/deployments/", _ok({"deployment_status": "FAILED"})),
                StubRoute("GET", "/failure", Response(404, {})),
                StubRoute("GET", "/events", _ok({"events": _ORPHAN_EVENTS})),
                StubRoute("GET", "/info", _ok({"version": _VERSION})),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(404, {}))],
        ),
    )
    assert app.install(_install_args()).installed_version == _VERSION
    assert sum("/events" in p for p in transport.paths("GET")) == 1, (
        "the orphan path must not settle: it has its own positive evidence"
    )


# ── The failing pod has to survive the print budget ──────────────────────────


def test_the_failing_pod_survives_a_healthy_pods_bulk(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """What made FND-831's own item (1) unverifiable from its CI log.

    `pod_describe` printed as "tail 200 of 542 lines" and the only pod that
    failed the install was in the dropped head, so the visible evidence was two
    healthy workers. A budget per pod cannot let one pod crowd out another, and
    unhealthy-first spends the pod budget on the pods that failed.
    """
    describe = _describe_pod(
        _FAILED_POD,
        status="Failed",
        init=(_KILLED_SEEDER,),
        containers=(_INITIALISING_APP,),
    ) + _describe_pod(
        _HEALTHY_POD, init=(_DONE_SEEDER,), containers=(_RUNNING_APP,), padding=400
    )
    _dump(
        monkeypatch,
        StubRoute("GET", "/failure", _snapshot_response(pod_describe=describe)),
        StubRoute("GET", "/events", _ok({"events": ""})),
    )
    out = capsys.readouterr().out
    assert f"pod_describe: {_FAILED_POD} — UNHEALTHY" in out
    assert "Exit Code:    137" in out, (
        "the failing container's own state is the evidence rule (1) turns on; "
        "printing 400 lines of a healthy pod instead is how it got lost"
    )
    assert out.index(_FAILED_POD) < out.index(_HEALTHY_POD), (
        "unhealthy pods first, or the pod budget spends itself on healthy ones"
    )


def test_an_unparseable_describe_is_still_printed_whole(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never silently drop a section the parser did not recognise."""
    _dump(
        monkeypatch,
        StubRoute(
            "GET", "/failure", _snapshot_response(pod_describe="something unexpected")
        ),
        StubRoute("GET", "/events", _ok({"events": ""})),
    )
    out = capsys.readouterr().out
    assert "--- pod_describe" in out and "something unexpected" in out


def test_only_so_many_pods_are_printed_and_the_rest_are_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A budget that drops pods silently reads as "that was all of them"."""
    describe = "".join(
        _describe_pod(f"openapi-worker-{i}", containers=(_RUNNING_APP,))
        for i in range(app._DESCRIBE_MAX_PODS + 2)
    )
    _dump(
        monkeypatch,
        StubRoute("GET", "/failure", _snapshot_response(pod_describe=describe)),
        StubRoute("GET", "/events", _ok({"events": ""})),
    )
    out = capsys.readouterr().out
    assert "2 further pod(s) not printed" in out
    assert "openapi-worker-7" in out


# ── "unknown" is not a version ───────────────────────────────────────────────
# LM's own code: `version_text = attributes.get("atlanAppCurrentVersion",
# "unknown")` (tenant_apps_manager/store/tenant_app_store.py), commented
# "Semantic version (if available)". The Atlas attribute is optional, so a
# perfectly reconciled install can still report the placeholder — a live azure
# tenant did exactly that after a SUCCEEDED deployment.


@pytest.mark.parametrize("placeholder", ["unknown", "UNKNOWN", " unknown ", "n/a"])
def test_a_placeholder_reads_as_no_version(placeholder: str) -> None:
    payload = {"installed": {"version_text": placeholder}}
    assert app._extract_version(payload) == "", (
        "a placeholder must read as absent. Returning it turns 'the tenant "
        "cannot tell us what it runs' into 'the tenant runs something called "
        "unknown', which reads like a mismatch and hides the real problem"
    )


def test_a_real_version_alongside_a_placeholder_still_wins() -> None:
    # Order matters: version_text is checked first and is the placeholder here.
    payload = {"installed": {"version_text": "unknown", "version": _VERSION}}
    assert app._extract_version(payload) == _VERSION


# ── Reading app_id without PyYAML ────────────────────────────────────────────
# The two call sites do not share an interpreter: prepare-tenant runs on the
# runner's system Python (PyYAML present), the per-leg verify runs after
# `uv sync` has put a project venv on PATH (PyYAML absent). Requiring the package
# meant the version check — the last gate before pytest — died on an import in
# every e2e leg while working perfectly in the job before it.


@pytest.fixture
def _no_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `import yaml` fail, as it does inside a connector's venv."""
    real_import = builtins.__import__

    def _fail(name: str, *args: object, **kwargs: object) -> object:
        if name == "yaml":
            raise ModuleNotFoundError("No module named 'yaml'")
        return real_import(name, *args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(builtins, "__import__", _fail)


@pytest.mark.usefixtures("_no_yaml")
def test_app_id_is_read_without_pyyaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "atlan.yaml").write_text(
        f"name: openapi\ndisplay_name: OpenAPI\napp_id: {_APP_ID}\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    assert app.resolve_app_id("") == _APP_ID


@pytest.mark.parametrize(
    "line, expected",
    [
        (f"app_id: {_APP_ID}", _APP_ID),
        (f'app_id: "{_APP_ID}"', _APP_ID),
        (f"app_id: '{_APP_ID}'", _APP_ID),
        (f"app_id:    {_APP_ID}   # the registered id", _APP_ID),
        (f"app_id:\t{_APP_ID}", _APP_ID),
    ],
)
def test_the_scan_handles_the_shapes_atlan_yaml_uses(line: str, expected: str) -> None:
    assert app._scan_app_id(f"name: openapi\n{line}\nport: 8000\n") == expected


def test_an_indented_app_id_is_never_picked_up() -> None:
    """The wrong-app direction, and the only one that could pass silently.

    A nested `app_id` belongs to some inner stanza. Installing against it would
    look entirely successful while targeting a different app.
    """
    text = "name: openapi\nentrypoints:\n  - name: sync\n    app_id: 00000000-dead-beef-0000-000000000000\n"
    assert app._scan_app_id(text) == ""


def test_a_commented_out_app_id_is_not_read() -> None:
    assert app._scan_app_id(f"# app_id: {_APP_ID}\nname: openapi\n") == ""


def test_a_missing_app_id_scans_to_empty() -> None:
    assert app._scan_app_id("name: openapi\nport: 8000\n") == ""


@pytest.mark.usefixtures("_no_yaml")
def test_a_missing_app_id_still_errors_without_pyyaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The fallback must not turn "no app_id" into a silent empty id.
    (tmp_path / "atlan.yaml").write_text("name: openapi\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(app.TenantAppError, match="no app_id"):
        app.resolve_app_id("")


@pytest.mark.usefixtures("_no_yaml")
def test_a_mis_scan_cannot_reach_a_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """validate_app_id is the backstop: a non-UUID never becomes a request path."""
    (tmp_path / "atlan.yaml").write_text("app_id: not-a-uuid\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(TenantApiError, match="invalid app_id"):
        app.verify(argparse.Namespace(base_url=_TENANT, app_id="", expected=_VERSION))


def test_pyyaml_is_still_preferred_when_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A real parser handles shapes the scan does not; it stays the primary path.
    (tmp_path / "atlan.yaml").write_text(
        f"app_id: {_APP_ID}\nnested:\n  app_id: wrong\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    assert app.resolve_app_id("") == _APP_ID


# ── Resolving the version through the catalog ────────────────────────────────
# Taken from a live azure tenant whose version_text was the placeholder:
#
#   catalog.app_version.version_id = '019fdc06-dbe3-7992-93a0-1791575164b3'
#   catalog.app_version.version    = 'sdr-test-1024d47f'
#   installed.version_id           = '019fdc06-dbe3-7992-93a0-1791575164b3'
#
# Matching UUIDs make this exact identity. A MISMATCH must never resolve: /info
# describes the LATEST catalog version, so reading its string regardless would
# report the newest version as installed — the silent wrong-version pass FND-31
# exists to prevent.

_UUID = "019fdc06-dbe3-7992-93a0-1791575164b3"


def _info(installed_id: str, version: str = _VERSION, text: str = "unknown") -> dict:
    return {
        "catalog": {"app_version": {"version_id": _UUID, "version": version}},
        "installed": {"version_id": installed_id, "version_text": text},
    }


def test_a_matching_uuid_resolves_the_real_version() -> None:
    assert app.resolve_version_via_catalog(_info(_UUID)) == _VERSION


def test_a_mismatched_uuid_never_resolves() -> None:
    assert app.resolve_version_via_catalog(_info("some-other-uuid")) == "", (
        "the catalog describes the LATEST version, not necessarily the installed "
        "one. Resolving on a mismatch would report the newest version as "
        "installed — a silent wrong-version pass."
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"installed": {"version_id": _UUID}},  # no catalog
        {
            "catalog": {"app_version": {"version_id": _UUID, "version": "v"}}
        },  # no installed
        {"catalog": {"app_version": "not-a-dict"}, "installed": {"version_id": _UUID}},
        {
            "catalog": {"app_version": {"version": "v"}},
            "installed": {"version_id": _UUID},
        },
    ],
)
def test_an_incomplete_payload_never_resolves(payload: dict) -> None:
    assert app.resolve_version_via_catalog(payload) == ""


def test_an_absent_installed_uuid_never_resolves() -> None:
    # Both sides empty would otherwise compare equal and resolve on nothing.
    assert app.resolve_version_via_catalog(_info("")) == ""
    assert (
        app.resolve_version_via_catalog(
            {
                "catalog": {"app_version": {"version_id": "", "version": "v"}},
                "installed": {"version_id": ""},
            }
        )
        == ""
    )


def test_a_placeholder_in_the_catalog_does_not_resolve() -> None:
    assert app.resolve_version_via_catalog(_info(_UUID, version="unknown")) == ""


def test_the_readback_uses_the_catalog_when_version_text_is_a_placeholder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """End to end: the exact shape the live tenant returned."""
    _wire(
        monkeypatch,
        StubTransport(routes=[StubRoute("GET", "/info", _ok(_info(_UUID)))]),
    )
    resolved = app._installed_version(
        TenantClient(base_url=_TENANT, bearer="t"), _APP_ID
    )
    assert resolved == _VERSION
    out = capsys.readouterr().out
    assert "resolved to" in out and "version_id" in out, (
        "resolving via a fallback must say so — a reader comparing this against "
        "the tenant UI should know which field the answer came from"
    )
    assert "no version could be read" not in out


def test_the_info_shape_is_dumped_when_no_version_can_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole point: decide the next step from the payload, not a guess."""
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute(
                    "GET",
                    "/info",
                    _ok(
                        {
                            "app_id": _APP_ID,
                            "catalog": {
                                "app_name": "openapi",
                                "app_version": {
                                    "version_id": "019fdc06-dbe3-7992",
                                    "version": _VERSION,
                                    "image_url": _IMAGE,
                                    "config": "a: 1\nb: 2\n",
                                },
                            },
                            # A DIFFERENT UUID, so the catalog cannot resolve it
                            # — the catalog only ever describes the latest
                            # version. This is the unresolvable case, which is
                            # exactly when the dump has to appear.
                            "installed": {
                                "version_id": "a-different-uuid",
                                "version_text": "unknown",
                                "deployment_name": "production",
                            },
                        }
                    ),
                )
            ]
        ),
    )
    assert (
        app._installed_version(TenantClient(base_url=_TENANT, bearer="t"), _APP_ID)
        == ""
    )
    out = capsys.readouterr().out
    assert "app info (no version could be read)" in out
    # The identifiers a reader needs to work out what the tenant runs.
    assert "installed.version_id = 'a-different-uuid'" in out
    assert f"catalog.app_version.version = '{_VERSION}'" in out
    assert f"catalog.app_version.image_url = '{_IMAGE}'" in out
    # NOT the config blob: burying the identifiers is how the last diagnostic
    # gap happened.
    assert "a: 1" not in out


def test_no_dump_when_the_version_reads_fine(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute(
                    "GET", "/info", _ok({"installed": {"version_text": _VERSION}})
                )
            ]
        ),
    )
    app._installed_version(TenantClient(base_url=_TENANT, bearer="t"), _APP_ID)
    assert "no version could be read" not in capsys.readouterr().out


def test_verify_distinguishes_unreadable_from_wrong(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unverifiable tenant and a wrong-version tenant need different hunts."""
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute(
                    "GET", "/info", _ok({"installed": {"version_text": "unknown"}})
                )
            ]
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.verify(
            argparse.Namespace(base_url=_TENANT, app_id=_APP_ID, expected=_VERSION)
        )
    message = str(excinfo.value)
    assert "did not report a version at all" in message
    assert "concurrent e2e run" not in message, (
        "the concurrent-run hint is for a genuine mismatch; offering it here "
        "sends the reader after a race that did not happen"
    )


def test_install_fails_when_it_cannot_confirm_the_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """prepare-tenant must fail here rather than leave it to every leg.

    It went green while reporting a placeholder, and both e2e legs then failed on
    their own version check — N confusing failures instead of one clear one. This
    job's whole purpose is leaving the tenant on the version under test, so it has
    to confirm that before reporting success.
    """
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                # Reconciled fine, but reports a placeholder no catalog can resolve.
                StubRoute("GET", "/info", _ok(_info("a-different-uuid"))),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(404, {}))],
        ),
    )
    with pytest.raises(app.TenantAppError) as excinfo:
        app.install(_install_args())
    message = str(excinfo.value)
    assert "cannot be confirmed" in message
    assert "no usable version" in message, (
        "an unverifiable tenant and a wrong-version tenant need different hunts"
    )


def test_install_succeeds_when_the_catalog_resolves_the_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", Response(404, {})),
                StubRoute("POST", "/marketplace/publish", _ok({"version_id": "v1"})),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _ok(_info(_UUID))),
            ],
            sticky=[StubRoute("GET", "/releases/", Response(404, {}))],
        ),
    )
    assert app.install(_install_args()).installed_version == _VERSION


def test_verify_still_names_the_race_on_a_real_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok({"installed": {"version_text": "older"}}))
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="concurrent e2e run"):
        app.verify(
            argparse.Namespace(base_url=_TENANT, app_id=_APP_ID, expected=_VERSION)
        )


# ── FND-2057: asking the pod once samples an instant ─────────────────────────
# `verify` runs in the e2e leg immediately before the pod-served setup-route
# reads that FND-2057 watched time out on two of three clouds. Its pod probe
# took one reading, and one reading lands somewhere inside the window the
# layers below it are wrong about: LM's install record flips when the install
# lands, while the rollout that replaces the pod is still in flight. Taken
# there, the read reports silence, `verify` falls through to the records, and
# the leg announces — accurately and uselessly — that it verified at the
# INSTALL-RECORD layer and that the pod itself was NOT asked.


class _FlakyPod:
    """Raises a transport fault *fails* times, then serves *then*."""

    def __init__(self, fails: int, then: Response) -> None:
        self.fails = fails
        self.then = then
        self.reads = 0
        self.other: list[str] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        timeout: int = 60,
    ) -> Response:
        if app.BUILD_IDENTITY_CONFIGMAP_ID not in path:
            self.other.append(path)
            return _ok({"version": _VERSION})
        self.reads += 1
        if self.reads <= self.fails:
            raise TenantApiError(
                f"GET {path} could not reach {_TENANT}: The read operation timed out"
            )
        return self.then


def test_a_pod_still_reconciling_is_waited_for_not_written_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two silences then the right answer: the POD layer decides, as it should.

    Before this, the first silence ended it and the leg fell through to LM's
    install record — the record the install wrote and never revisited.
    """
    pod = _FlakyPod(fails=2, then=_pod_identity(_VERSION))
    monkeypatch.setattr(TenantClient, "request", pod.request)

    assert app.verify(_verify_args(_VERSION, pod_wait_seconds=300)) == _VERSION
    assert pod.reads == 3
    assert not pod.other, (
        "the pod answered, so no marketplace record should have been consulted "
        "at all — a record read here means the fallback still fired"
    )


def test_without_the_wait_the_same_tenant_degrades_to_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: `pod_wait_seconds=0` is the pre-FND-2057 behaviour exactly.

    A passing test above proves nothing unless the same fixture fails without
    the fix. Here the identical flaky pod is asked once, the answer is silence,
    and the verdict comes from the install record instead — while the pod that
    would have answered on the next read is never asked again.
    """
    pod = _FlakyPod(fails=2, then=_pod_identity(_VERSION))
    monkeypatch.setattr(TenantClient, "request", pod.request)

    assert app.verify(_verify_args(_VERSION, pod_wait_seconds=0)) == _VERSION
    assert pod.reads == 1
    assert pod.other, "it fell back to the marketplace records, as it used to"


def test_a_404_is_not_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """An image whose SDK predates the route must not pay the wait.

    That is most of the fleet, and it is the failure mode a wait invites: a
    404 is the route ANSWERING, so re-asking it buys nothing but minutes. The
    split between "nothing answered" and "answered no" is the whole design.
    """
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[], sticky=[StubRoute("GET", "/info", _ok({"version": _VERSION}))]
        ),
    )

    assert app.verify(_verify_args(_VERSION, pod_wait_seconds=600)) == _VERSION

    asked = [p for p in transport.paths("GET") if app.BUILD_IDENTITY_CONFIGMAP_ID in p]
    assert len(asked) == 1, (
        "a 404 was re-asked; every app on an older pin would now pay the full "
        f"pod wait on every leg (asked {len(asked)} times)"
    )


def test_a_5xx_is_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 503 is the edge having no pod to route to yet, not a verdict."""
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    Response(status=503, body={"detail": "no healthy upstream"}),
                ),
            ],
            sticky=[
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity(_VERSION),
                ),
            ],
        ),
    )

    assert app.verify(_verify_args(_VERSION, pod_wait_seconds=300)) == _VERSION

    asked = [p for p in transport.paths("GET") if app.BUILD_IDENTITY_CONFIGMAP_ID in p]
    assert len(asked) == 2


def test_a_pod_that_never_answers_is_bounded_and_says_it_waited(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The wait must end, and the warning must not read like a stale SDK pin.

    Both silences printed the same sentence before — "either the deployed image
    runs an SDK predating it, or the pod is not the one this run deployed" —
    and a reader picking the first of those, on a leg where it was the second,
    is FND-2057's day in the VPN.
    """
    pod = _FlakyPod(fails=10**9, then=_pod_identity(_VERSION))
    monkeypatch.setattr(TenantClient, "request", pod.request)
    # The budget is spent against a clock the suite's `_no_retry_sleep` fixture
    # advances by whatever the loop sleeps, so 300s of waiting costs 30 reads
    # and no wall-clock time. Were the sleep merely discarded, this test would
    # spin at full speed for the real 300 seconds — see that fixture.

    assert app.verify(_verify_args(_VERSION, pod_wait_seconds=300)) == _VERSION

    warning = capsys.readouterr().out
    assert "never answered the build-identity route across 300s of retries" in warning
    assert "not an image whose SDK predates the route" in warning
    # It really polled, and it really stopped: 300s of budget at a 10s cadence.
    assert 2 <= pod.reads <= 32


def test_pod_wait_defaults_agree_across_the_two_files() -> None:
    """One physical event, one number — or the next reader asks which is right.

    The leg waits for the same reconcile twice: here, on the build-identity
    route, and a step later in `application_sdk.testing._setup_routes` on the
    pod-served configmap routes. Two different ceilings for one event would be
    a question with no answer, and the SDK constant is the one carrying the
    derivation.
    """
    root = Path(__file__).resolve().parents[3]
    sdk = (root / "application_sdk" / "testing" / "_setup_routes.py").read_text()
    assert f"DEFAULT_POD_RECONCILE_WAIT_SECONDS = {app.DEFAULT_POD_WAIT_SECONDS}" in sdk


def test_the_cli_path_is_bounded_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pod wait entered through `main` must end, not spin.

    Every other test here builds its own Namespace, so all of them pick their
    own budget. `main` does not: the parser supplies `--pod-wait-seconds`'
    default of 300, which is the number a real leg runs with — and the only way
    to exercise the wait as CI exercises it. This is the test that would have
    caught what the suite actually did for 300 wall-clock seconds per run,
    holding a capsys buffer the whole time, before `_no_retry_sleep` started
    advancing the clock.

    Bounded by READ COUNT rather than by elapsed time: the clock the loop reads
    is the fixture's, so wall time proves nothing here and would only make the
    assertion flaky on a slow runner.
    """
    pod = _FlakyPod(fails=10**9, then=_pod_identity(_VERSION))
    monkeypatch.setattr(TenantClient, "request", pod.request)

    assert (
        app.main(
            [
                "verify",
                "--base-url",
                _TENANT,
                "--app-id",
                _APP_ID,
                "--expected",
                _VERSION,
            ]
        )
        == 0
    ), "the pod stayed silent but the install record answered, which is a pass"

    # 300s of budget at a 10s cadence, plus the read that finds the deadline
    # spent. A spin would be in the millions.
    assert pod.reads <= 32, f"the pod wait did not bound itself ({pod.reads} reads)"
    out = capsys.readouterr().out
    assert "never answered the build-identity route across 300s" in out
    assert "verified at the INSTALL-RECORD layer" in out, (
        "the leg must still say the pod was not the thing it verified against"
    )


def test_a_stubbed_sleep_still_moves_the_clock() -> None:
    """The fixture contract every deadline loop in this suite depends on.

    Stated as a test because it is load-bearing and invisible: a future edit
    restoring the simpler `lambda: None` stub would pass every other test in
    this file and quietly reintroduce a 300-second busy spin.
    """
    before = time.monotonic()
    time.sleep(120)
    assert time.monotonic() - before >= 120


# ── Build-identity module probe ──────────────────────────────────────────────


def test_build_identity_probe_finds_the_module_at_either_sdk_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An SDK predating ``application_sdk.common`` still counts as serving it.

    ``find_spec`` raises for a missing parent package; that must not end the
    scan before the older ``application_sdk.app`` path is asked.
    """

    def old_sdk(name: str) -> object | None:
        if name.startswith("application_sdk.common"):
            raise ModuleNotFoundError(name)
        return object() if name == "application_sdk.app.build_identity" else None

    monkeypatch.setattr(importlib.util, "find_spec", old_sdk)
    assert app._local_sdk_serves_build_identity() is True

    # An SDK past v4.0.0, where only the common path is left.
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: (
            object() if name == "application_sdk.common.build_identity" else None
        ),
    )
    assert app._local_sdk_serves_build_identity() is True

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert app._local_sdk_serves_build_identity() is False


# ── Restore after a failed prepare-tenant (CONAT-7994) ───────────────────────

_PREVIOUS_ID = "01a1cf05-473d-7600-9726-cfa53f2ef72e"


def _restore_args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "base_url": _TENANT,
        "app_id": _APP_ID,
        "version_id": _PREVIOUS_ID,
        "expected": "1.0.0",
        "rolled_back_from": _VERSION,
        "install_retry_seconds": 0,
        "timeout_seconds": 600,
        "pod_wait_seconds": 60,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _installed(version_id: str, version: str = "1.0.0") -> Response:
    return _ok({"installed": {"version": version, "version_id": version_id}})


def test_install_records_the_previous_version_before_publishing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    Response(status=400, body={"detail": "rejected"}),
                ),
            ]
        ),
    )
    with pytest.raises((app.TenantAppError, app.PublishBodyError, TenantApiError)):
        app.install(_install_args())

    written = out.read_text()
    assert "previous_version=1.0.0\n" in written
    assert f"previous_version_id={_PREVIOUS_ID}\n" in written, (
        "the prior version must be on the step outputs even when the publish "
        "fails, or the restore step has nothing to put back"
    )


def test_restore_force_installs_the_previous_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed("other-id", _VERSION)),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
            ]
        ),
    )
    assert app.restore(_restore_args()) == "1.0.0"
    assert transport.body_for("/install") == {
        "version_id": _PREVIOUS_ID,
        "force_install": True,
    }
    assert not any("/marketplace/publish" in p for p in transport.paths("POST")), (
        "restore re-installs an existing version; it must never publish one"
    )


def test_restore_is_a_noop_when_the_tenant_already_runs_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
                StubRoute(
                    "GET",
                    f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}",
                    _pod_identity("1.0.0"),
                ),
            ]
        ),
    )
    assert app.restore(_restore_args()) == "1.0.0"
    assert transport.paths("POST") == []


@pytest.mark.parametrize(
    "pod",
    [
        # The default 404: an SDK that predates the route, or a route that failed.
        None,
        # Silence: nothing answered at all.
        Response(status=503, body={"detail": "unavailable"}),
        # Answered, but without a build id to compare.
        _pod_identity(""),
    ],
    ids=["rejected", "transient", "no-build-id"],
)
def test_restore_noop_needs_the_pod_to_name_another_build(
    monkeypatch: pytest.MonkeyPatch, pod: Response | None
) -> None:
    """F-e4e33a: an unreadable pod is not evidence it left the build under test.

    The record already names the prior UUID, but the pod may still be serving
    the broken build while its identity read fails, so restore force-installs.
    """
    routes = [
        StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
        StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
        StubRoute("GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})),
        StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
    ]
    # Sticky: the pod gives the same answer before and after the force-install.
    sticky = (
        [StubRoute("GET", f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}", pod)]
        if pod is not None
        else []
    )
    transport = _wire(monkeypatch, StubTransport(routes=routes, sticky=sticky))
    assert app.restore(_restore_args(pod_wait_seconds=0)) == "1.0.0"
    assert any("/install" in p for p in transport.paths("POST")), (
        "a record naming the prior UUID must not short-circuit unless the pod "
        "positively reports a different build"
    )


def test_restore_fails_when_the_install_record_does_not_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed("other-id", _VERSION)),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _installed("other-id", _VERSION)),
            ]
        ),
    )
    with pytest.raises(app.TenantAppError, match="restore did not take"):
        app.restore(_restore_args())


def test_restore_rejects_a_malformed_version_id_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _wire(monkeypatch, StubTransport(routes=[]))
    with pytest.raises(TenantApiError, match="invalid version_id"):
        app.restore(_restore_args(version_id="../../evil"))
    assert transport.calls == []


def test_install_records_the_previous_uuid_when_the_version_is_unresolved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A placeholder version string the catalog cannot resolve still has a UUID.

    The catalog describes a NEWER version, so neither resolver can name the
    installed one — but the restore installs by UUID, so it must still be
    recorded, or a later failure leaves the restore step gated off.
    """
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _ok(_info(_PREVIOUS_ID))),
                StubRoute(
                    "POST",
                    "/marketplace/publish",
                    Response(status=400, body={"detail": "rejected"}),
                ),
            ]
        ),
    )
    with pytest.raises((app.TenantAppError, app.PublishBodyError, TenantApiError)):
        app.install(_install_args(version="9.9.9"))

    written = out.read_text()
    assert f"previous_version_id={_PREVIOUS_ID}\n" in written
    assert f"previous_version={app.UNRESOLVED_PREVIOUS_VERSION}\n" in written


_POD_ROUTE = f"/configmaps/{app.BUILD_IDENTITY_CONFIGMAP_ID}"


def test_restore_fails_when_the_pod_still_serves_the_build_under_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-67854d: a matching install record is not proof the pod moved."""
    _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed("other-id", _VERSION)),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute("GET", "/deployments/", _ok({"deployment_status": "FAILED"})),
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
            ],
            sticky=[StubRoute("GET", _POD_ROUTE, _pod_identity(_VERSION))],
        ),
    )
    monkeypatch.setattr(app, "_dump_failure", lambda *_a, **_k: None)
    with pytest.raises(app.TenantAppError, match="still reports build"):
        app.restore(_restore_args())


def test_restore_waits_for_the_old_pod_to_be_replaced(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed("other-id", _VERSION)),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
                StubRoute("GET", _POD_ROUTE, _pod_identity(_VERSION)),
                StubRoute("GET", _POD_ROUTE, _pod_identity("1.0.0")),
            ],
        ),
    )
    assert app.restore(_restore_args()) == "1.0.0"
    assert len([p for p in transport.paths("GET") if _POD_ROUTE in p]) == 2
    assert "verified at the POD layer" in capsys.readouterr().out


def test_restore_noop_is_refused_while_the_pod_serves_the_build_under_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The entry no-op makes the same record-only assumption, so it asks the pod too."""
    transport = _wire(
        monkeypatch,
        StubTransport(
            routes=[
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
                StubRoute("GET", _POD_ROUTE, _pod_identity(_VERSION)),
                StubRoute("POST", "/install", _ok({"deployment_id": "d1"})),
                StubRoute(
                    "GET", "/deployments/", _ok({"deployment_status": "SUCCEEDED"})
                ),
                StubRoute("GET", "/info", _installed(_PREVIOUS_ID)),
                StubRoute("GET", _POD_ROUTE, _pod_identity("1.0.0")),
            ],
        ),
    )
    assert app.restore(_restore_args()) == "1.0.0"
    assert any("/install" in p for p in transport.paths("POST")), (
        "a record that already names the prior UUID must not short-circuit while "
        "the pod still serves the build under test"
    )
