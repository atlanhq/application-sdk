"""Tests for fetch_dataforge_source.py — resolution, normalization, emission.

The script's security contract is split: IT only fetches and re-shapes,
printing a JSON env map to stdout; masking and ``$GITHUB_ENV`` writes belong
to export_extra_env.py's audited two-pass call sites. So these tests cover the
resolution chains (resource / managed), the field normalization, and the
stdout/stderr split — and pin the workflow/action call-site shape that keeps
credential values out of the log (command substitution feeding the two-pass
exporter).
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]

import fetch_dataforge_source as fds
from _workflows import (
    ACTIONS,
    FETCH_DATAFORGE_SOURCE,
    SDK_SCRIPTS_PATH,
    Doc,
    calls_local_action,
    load_action,
    load_workflow,
    step_named,
    steps,
)

_REPO_ROOT = _SCRIPTS_DIR.parents[1]

# ── Fixtures ──────────────────────────────────────────────────────────────────

_POSTGRES_DATA = {
    "type": "postgres",
    "provider": "aws",
    "host": "db.example.internal",
    "port": 5432,
    "database": "dataforge",
    "username": "df_user",
    "password": "s3cret",
    "jdbc_url": "jdbc:postgresql://db.example.internal:5432/dataforge",
    "iam": {"enabled": False},
    "metadata": {"request_id": "r-1"},
}


def _resource_doc(status="PROVISIONED", data=_POSTGRES_DATA):
    return {"id": "res-1", "status": status, "artifacts": {"data": data}}


# ── Export map (verbatim pass-through) ───────────────────────────────────────


def test_exports_every_raw_scalar_verbatim_prefixed():
    out = fds.build_exports(_POSTGRES_DATA, "postgres")
    # Field names come straight from dataforge — no interpretation.
    assert out["E2E_POSTGRES_HOST"] == "db.example.internal"
    assert out["E2E_POSTGRES_PORT"] == "5432"
    assert out["E2E_POSTGRES_DATABASE"] == "dataforge"
    assert out["E2E_POSTGRES_USERNAME"] == "df_user"
    assert out["E2E_POSTGRES_PASSWORD"] == "s3cret"
    assert out["E2E_POSTGRES_JDBC_URL"].startswith("jdbc:postgresql://")
    # No canonical shape is imposed.
    assert not any(k.startswith("E2E_SOURCE_HOST") for k in out)


def test_non_basic_auth_shapes_pass_through_unmangled():
    """IAM-role/key-pair/OAuth sources have no username/password to fake."""
    raw = {
        "iam_role_arn": "arn:aws:iam::1:role/e2e",
        "external_id": "ext-1",
        "region": "us-east-1",
        "host": "db.internal",
        "database": "app",
    }
    out = fds.build_exports(raw, "postgres")
    assert out["E2E_POSTGRES_IAM_ROLE_ARN"] == "arn:aws:iam::1:role/e2e"
    assert out["E2E_POSTGRES_EXTERNAL_ID"] == "ext-1"
    assert "E2E_POSTGRES_PASSWORD" not in out  # nothing invented


def test_saas_shape_passes_through():
    raw = {
        "tenant_id": "t-1",
        "client_id": "c-1",
        "client_secret": "cs-1",
        "workspace_id": "w-1",
    }
    out = fds.build_exports(raw, "powerbi")
    assert out["E2E_POWERBI_TENANT_ID"] == "t-1"
    assert out["E2E_POWERBI_CLIENT_SECRET"] == "cs-1"


def test_nested_values_go_to_extra_json_and_raw_holds_scalars():
    out = fds.build_exports(_POSTGRES_DATA, "postgres")
    extra = json.loads(out["E2E_SOURCE_EXTRA_JSON"])
    assert extra == {"iam": {"enabled": False}, "metadata": {"request_id": "r-1"}}
    raw = json.loads(out["E2E_SOURCE_RAW_JSON"])
    assert raw["password"] == "s3cret"
    assert "iam" not in raw


def test_env_names_are_sanitized_and_output_prefix_respected():
    out = fds.build_exports({"https-url": "https://x"}, "metabase", "META_BASE")
    assert out["E2E_META_BASE_HTTPS_URL"] == "https://x"


def test_datasource_breadcrumb_is_exported():
    """tests-reusable's source-selection notice keys off this."""
    out = fds.build_exports(_POSTGRES_DATA, "postgres")
    assert out["E2E_SOURCE_DATASOURCE"] == "postgres"


def test_all_values_are_strings():
    """export_extra_env.parse rejects non-scalars — the hand-off must be safe."""
    out = fds.build_exports(_POSTGRES_DATA, "postgres")
    assert all(isinstance(v, str) for v in out.values())


# ── HTTP error hardening (the error body is never echoed) ────────────────────


class _FakeHTTPError(fds.urllib.error.HTTPError):
    """HTTPError with a controllable body (the real one reads from a socket)."""

    def __init__(self, code, body: bytes):
        super().__init__("https://b/api", code, "msg", None, None)
        self._body = body

    def read(self, *args, **kwargs):
        return self._body


def _http_error(code, body: bytes):
    return _FakeHTTPError(code, body)


def test_error_body_credential_value_never_reaches_message(monkeypatch):
    """A credential-shaped value embedded in a dataforge error body must NOT
    appear in the raised error (which is printed to stderr before any masking
    exists)."""
    secret = "df_live_secretvalue_123"
    body = json.dumps({"error": "vault_item_missing", "detail": secret}).encode()
    monkeypatch.setattr(
        fds.urllib.request,
        "urlopen",
        lambda req, timeout=0: (_ for _ in ()).throw(_http_error(404, body)),
    )
    with pytest.raises(fds.DataforgeSourceError) as excinfo:
        fds._http_get("https://b/api/v1/resources/res-1", "k")
    msg = str(excinfo.value)
    assert secret not in msg
    assert "404" in msg
    assert "vault_item_missing" in msg  # allowlisted failure class survives


def test_error_body_unrecognized_class_collapses_to_request_failed(monkeypatch):
    """A non-allowlisted error field — or one carrying a value — collapses to
    the generic class, so nothing body-derived reaches stderr."""
    secret = "p@ssw0rd-value"
    body = json.dumps({"error": secret}).encode()
    monkeypatch.setattr(
        fds.urllib.request,
        "urlopen",
        lambda req, timeout=0: (_ for _ in ()).throw(_http_error(500, body)),
    )
    with pytest.raises(fds.DataforgeSourceError) as excinfo:
        fds._http_get("https://b/api/v1/resources/res-1", "k")
    msg = str(excinfo.value)
    assert secret not in msg
    assert "request_failed" in msg


def test_error_body_non_json_yields_generic_class(monkeypatch):
    monkeypatch.setattr(
        fds.urllib.request,
        "urlopen",
        lambda req, timeout=0: (_ for _ in ()).throw(
            _http_error(502, b"<html>bad gateway</html>")
        ),
    )
    with pytest.raises(fds.DataforgeSourceError, match="request_failed"):
        fds._http_get("https://b/api/v1/resources/res-1", "k")


def test_paused_resource_class_survives_and_is_distinct(monkeypatch):
    """A paused pin (dataforge FND-1992) surfaces as `resource_paused`, not the
    opaque `request_failed` — so the log (and the wake step) can tell "resume
    it" apart from a missing resource. The resource id in the body must not
    leak into the message beyond the allowlisted class."""
    body = json.dumps(
        {
            "error": "resource_paused",
            "message": "pinned resource abc is PAUSED, not PROVISIONED",
            "resource_id": "abc",
            "status": "PAUSED",
        }
    ).encode()
    monkeypatch.setattr(
        fds.urllib.request,
        "urlopen",
        lambda req, timeout=0: (_ for _ in ()).throw(_http_error(404, body)),
    )
    with pytest.raises(fds.DataforgeSourceError) as excinfo:
        fds._http_get("https://b/api/v1/resources/res-1", "k")
    msg = str(excinfo.value)
    assert "resource_paused" in msg
    assert "request_failed" not in msg
    # Only the allowlisted class may reach the message: the body's resource_id
    # (like any other body field) must not, since this write happens before any
    # masking. Guards the security contract if error construction ever changes.
    assert "abc" not in msg


def test_no_credential_source_class_survives(monkeypatch):
    """The endpoint's own not-resolvable code reads as itself, not
    request_failed."""
    body = json.dumps({"error": "no_credential_source", "message": "none"}).encode()
    monkeypatch.setattr(
        fds.urllib.request,
        "urlopen",
        lambda req, timeout=0: (_ for _ in ()).throw(_http_error(404, body)),
    )
    with pytest.raises(fds.DataforgeSourceError) as excinfo:
        fds._http_get("https://b/api/v1/resources/res-1", "k")
    msg = str(excinfo.value)
    assert "no_credential_source" in msg
    # The whole point of allowlisting this class is to distinguish it from a
    # generic failure, so it must NOT also collapse to request_failed.
    assert "request_failed" not in msg


# ── Resolution: resource mode ─────────────────────────────────────────────────


def test_main_without_oidc_env_fails_before_any_request(monkeypatch, capsys):
    """No runner OIDC endpoint -> actionable error, zero network calls."""
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)

    def boom(*a, **k):  # any HTTP call would be a bug
        raise AssertionError("no request may be made without OIDC env")

    monkeypatch.setattr(fds, "_http_get", boom)
    assert fds.main(["--datasource", "postgres", "--resource-id", "r"]) == 1
    assert "id-token" in capsys.readouterr().err


def test_main_stdout_is_pure_json(monkeypatch, capsys):
    """stdout must be command-substitution-safe: one JSON object, nothing else."""
    monkeypatch.setattr(
        fds, "_github_oidc_token", lambda audience="dataforge": "oidc-jwt"
    )
    monkeypatch.setattr(fds, "_exchange_for_service_token", lambda b, o: "svc")
    monkeypatch.setattr(
        fds,
        "resolve_via_endpoint",
        lambda *a, **k: (
            {
                "host": "db.example.internal",
                "username": "u",
                "password": "s3cret",
                "database": "d",
            },
            "res-1",
        ),
    )

    assert fds.main(["--datasource", "postgres", "--resource-id", "res-1"]) == 0
    captured = capsys.readouterr()
    exports = json.loads(captured.out)  # would raise if stdout carried extras
    assert exports["E2E_POSTGRES_HOST"] == "db.example.internal"
    # Breadcrumbs go to stderr and never include values.
    assert "Resolved dataforge source" in captured.err
    assert "s3cret" not in captured.err


# ── Call-site shape guards ────────────────────────────────────────────────────
# The credential-safety property lives at the call site: stdout captured into
# a shell variable (never the log), then export_extra_env.py's mask-first
# two-pass — whose ordering is audited by test_export_extra_env.py's discovered
# call-site guard. There is one call site, the fetch-dataforge-source composite
# the integration and e2e tiers share (FND-6239). These pin the capture shape,
# which that guard cannot see (it audits export_extra_env invocations, not what
# fed them), that the composite is the only caller, and how the tiers call it.

_CAPTURE_SHAPE = re.compile(
    r"DF_ENV_JSON=\"\$\((?:python3|python)[^\n]*fetch_dataforge_source\.py"
)
_ACTION_DIR = ACTIONS / FETCH_DATAFORGE_SOURCE
# The tiers tests-reusable.yaml calls that fetch a source (FND-4676).
_FETCHING_TIERS = ("integration-tests-reusable.yaml", "e2e-tests-reusable.yaml")
_STEP_NAME = "Fetch connector source credentials from dataforge"


def _composite_step() -> Doc:
    (step,) = steps(load_action(FETCH_DATAFORGE_SOURCE))
    return step


def _with(step: Doc) -> Doc:
    found: Doc = step.get("with") or {}
    return found


def test_composite_captures_stdout() -> None:
    assert _CAPTURE_SHAPE.search(_composite_step()["run"]), (
        "fetch-dataforge-source must capture the fetch's stdout into "
        "DF_ENV_JSON via command substitution — echoing it to the log would "
        "print every credential value unmasked"
    )


def test_composite_runs_the_scripts_beside_it() -> None:
    """The scripts path is relative to the action, so the composite and the
    scripts come from the same checkout; moving either fails here."""
    step = _composite_step()
    relative = "${{ github.action_path }}/"
    scripts = str(step["env"]["DF_SCRIPTS"])
    assert scripts.startswith(relative)
    folder = (_ACTION_DIR / scripts.removeprefix(relative)).resolve()
    assert (folder / "fetch_dataforge_source.py") == Path(fds.__file__).resolve()
    assert (folder / "export_extra_env.py").is_file()
    run = str(step["run"])
    assert '"$DF_SCRIPTS/fetch_dataforge_source.py"' in run
    assert run.count('"$DF_SCRIPTS/export_extra_env.py"') == 2


def test_composite_inputs_reach_the_shell_through_env() -> None:
    """Never spliced into the script: `${{ }}` is substituted before bash
    parses it, so a caller-supplied value would run as code."""
    action = load_action(FETCH_DATAFORGE_SOURCE)
    step = _composite_step()
    assert step["shell"] == "bash"
    assert step["env"] == {
        "DF_DATASOURCE": "${{ inputs.datasource }}",
        "DF_MODE": "${{ inputs.mode }}",
        "DF_ENV_TIER": "${{ inputs.env-tier }}",
        "DF_OUTPUT_PREFIX": "${{ inputs.output-prefix }}",
        "DF_SCRIPTS": "${{ github.action_path }}/../../scripts",
    }
    assert set(action["inputs"]) == {"datasource", "mode", "env-tier", "output-prefix"}
    run = str(step["run"])
    assert "${{" not in run
    assert run.splitlines()[0].strip() == "set -euo pipefail"
    # The resource pin is a secret the tiers set as job env, never an input.
    assert '--resource-id "$DATAFORGE_RESOURCE_ID"' in run


def test_the_composite_is_the_only_caller() -> None:
    """Any other workflow, action or shell script naming the script outside
    a comment is a second fetch whose capture shape nothing here pins. Python
    modules are not scanned: dataforge_source_lifecycle.py imports this one
    in-process for its token exchange, and prints no env map to capture."""
    callers: set[str] = set()
    for pattern in ("*.y*ml", "*.sh"):
        for path in (_REPO_ROOT / ".github").rglob(pattern):
            text = path.read_text(encoding="utf-8")
            if any(
                "fetch_dataforge_source" in line and not line.lstrip().startswith("#")
                for line in text.splitlines()
            ):
                callers.add(path.relative_to(_REPO_ROOT).as_posix())
    assert callers == {".github/actions/fetch-dataforge-source/action.yaml"}


@pytest.mark.parametrize("workflow", _FETCHING_TIERS)
def test_tier_fetches_through_the_composite(workflow: str) -> None:
    jobs: dict[str, Doc] = load_workflow(workflow)["jobs"]
    holders = [
        (name, body)
        for name, body in jobs.items()
        if any(s.get("name") == _STEP_NAME for s in steps(body))
    ]
    assert len(holders) == 1, f"{workflow}: expected one job that fetches"
    _, body = holders[0]
    found = steps(body)
    step = step_named(body, _STEP_NAME)
    assert calls_local_action(step, FETCH_DATAFORGE_SOURCE), step.get("uses")
    assert step["if"] == (
        "inputs.dataforge-datasource != '' && env.E2E_SOURCE_ENV_JSON == ''"
    )
    # A failed fetch must not fail the job: the "Resolve ... source" step
    # after it is the compensating control.
    assert step["continue-on-error"] is True
    assert step["with"] == {
        "datasource": "${{ inputs.dataforge-datasource }}",
        "mode": "${{ inputs.dataforge-mode }}",
        "env-tier": "${{ inputs.dataforge-env-tier }}",
        "output-prefix": "${{ inputs.dataforge-output-prefix }}",
    }
    assert body["env"]["DATAFORGE_RESOURCE_ID"] == (
        "${{ secrets.DATAFORGE_RESOURCE_ID }}"
    )
    # The composite runs from the job.workflow_sha sparse checkout, so that
    # checkout must carry it and come first.
    (checkout,) = [s for s in found if _with(s).get("path") == SDK_SCRIPTS_PATH]
    assert checkout["with"]["ref"] == "${{ job.workflow_sha }}"
    assert ".github/actions/fetch-dataforge-source" in (
        checkout["with"]["sparse-checkout"].split()
    )
    assert found.index(checkout) < found.index(step)


# ── OIDC path (DATFORG-88) ────────────────────────────────────────────────────


def test_main_uses_oidc_and_endpoint(monkeypatch, capsys):
    """main() exchanges the runner's OIDC token and resolves via the
    datasource-credentials endpoint with the resource pin."""
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://runner.example/token")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "runner-req-token")

    calls = {}
    monkeypatch.setattr(
        fds, "_github_oidc_token", lambda audience="dataforge": "oidc-jwt"
    )

    def fake_exchange(base_url, oidc_token):
        calls["exchange"] = (base_url, oidc_token)
        return "service-token"

    def fake_endpoint(
        base_url, bearer, datasource, env_tier="", resource_id="", credential_id=""
    ):
        calls["endpoint"] = {
            "bearer": bearer,
            "datasource": datasource,
            "resource_id": resource_id,
            "credential_id": credential_id,
        }
        return {"host": "h", "username": "u", "password": "p", "database": "d"}, "res-1"

    monkeypatch.setattr(fds, "_exchange_for_service_token", fake_exchange)
    monkeypatch.setattr(fds, "resolve_via_endpoint", fake_endpoint)

    assert fds.main(["--datasource", "postgres", "--resource-id", "res-1"]) == 0
    exports = json.loads(capsys.readouterr().out)
    assert exports["E2E_POSTGRES_HOST"] == "h"
    assert calls["exchange"][1] == "oidc-jwt"
    assert calls["endpoint"]["bearer"] == "service-token"
    assert calls["endpoint"]["resource_id"] == "res-1"
    assert calls["endpoint"]["credential_id"] == ""


# ── dns_host (DATFORG-408): Twingate tunnels *.dataforge.atlan.dev ───────────

_DNS = "matillion-shared-a1b2c3.src.dataforge.atlan.dev"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("ec2-13-205-117-188.ap-south-1.compute.amazonaws.com", _DNS),
        ("15.207.215.237", _DNS),
        ("15.207.215.237:1025", f"{_DNS}:1025"),
        (
            "http://ec2-13-234-224-47.ap-south-1.compute.amazonaws.com:9300",
            f"http://{_DNS}:9300",
        ),
        ("https://u@db.example.com/p?q=1", f"https://u@{_DNS}/p?q=1"),
        ("[2001:db8::1]:5432", f"{_DNS}:5432"),
        ("[2001:db8::1]", _DNS),
        ("2001:db8::1", _DNS),
        ("http://[2001:db8::1]:9300/x", f"http://{_DNS}:9300/x"),
    ],
)
def test_dns_host_replaces_host_keeping_scheme_and_port(host, expected):
    out = fds.prefer_dns_host({"host": host, "dns_host": _DNS, "port": 80})
    assert out["host"] == expected
    assert out["original_host"] == host
    assert out["dns_host"] == _DNS
    assert out["port"] == 80


@pytest.mark.parametrize("dns_host", [None, "", "  ", 42])
def test_absent_dns_host_leaves_fields_untouched(dns_host):
    raw = {"host": "ec2-1-2-3-4.compute.amazonaws.com", "dns_host": dns_host}
    assert fds.prefer_dns_host(raw) == raw
    assert fds.prefer_dns_host({"host": "h"}) == {"host": "h"}


@pytest.mark.parametrize(
    "dns_host",
    [
        "https://x.dataforge.atlan.dev",
        "x.dataforge.atlan.dev:5432",
        "1.2.3.4x y",
        "nodots",
    ],
)
def test_malformed_dns_host_is_ignored(
    dns_host: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = {"host": "h.example.com", "dns_host": dns_host}
    assert fds.prefer_dns_host(raw) == raw
    assert "not a hostname" in capsys.readouterr().err


def test_dns_host_without_host_is_not_invented():
    raw = {"account": "acme", "dns_host": _DNS}
    assert fds.prefer_dns_host(raw) == raw


def test_conflicting_original_host_field_blocks_the_swap(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # E2E_<DS>_ORIGINAL_HOST must be the displaced AWS name or nothing: with a
    # different original_host already in the payload, host is left as is.
    raw = {"host": "h.example.com", "dns_host": _DNS, "original_host": "keep"}
    assert fds.prefer_dns_host(raw) == raw
    assert "original_host" in capsys.readouterr().err


def test_matching_original_host_field_still_swaps():
    out = fds.prefer_dns_host(
        {"host": "h.example.com", "dns_host": _DNS, "original_host": "h.example.com"}
    )
    assert out["host"] == _DNS
    assert out["original_host"] == "h.example.com"


@pytest.mark.parametrize(
    "host",
    [
        "https://db.example.com:abc",
        "https://db.example.com:70000",
        "db.example.com:70000",
        "[2001:db8::1]junk",
    ],
)
def test_unparseable_port_keeps_host(
    host: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = {"host": host, "dns_host": _DNS}
    assert fds.prefer_dns_host(raw) == raw
    assert "can't be parsed" in capsys.readouterr().err


def test_dns_host_does_not_mutate_input():
    raw = {"host": "h.example.com", "dns_host": _DNS}
    fds.prefer_dns_host(raw)
    assert raw == {"host": "h.example.com", "dns_host": _DNS}


def test_main_exports_dns_host_as_host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        fds, "_github_oidc_token", lambda audience="dataforge": "oidc-jwt"
    )
    monkeypatch.setattr(
        fds, "_exchange_for_service_token", lambda b, o: "service-token"
    )
    aws = "ec2-13-205-117-188.ap-south-1.compute.amazonaws.com"
    monkeypatch.setattr(
        fds,
        "resolve_via_endpoint",
        lambda *a, **k: ({"host": aws, "dns_host": _DNS, "username": "u"}, "res-1"),
    )
    assert fds.main(["--datasource", "matillion", "--resource-id", "res-1"]) == 0
    exports = json.loads(capsys.readouterr().out)
    assert exports["E2E_MATILLION_HOST"] == _DNS
    assert exports["E2E_MATILLION_ORIGINAL_HOST"] == aws
    assert exports["E2E_MATILLION_DNS_HOST"] == _DNS
    blob = json.loads(exports["E2E_SOURCE_RAW_JSON"])
    assert blob["host"] == _DNS and blob["original_host"] == aws


def test_managed_mode_pin_becomes_credential_id(monkeypatch, capsys):
    monkeypatch.setattr(
        fds, "_github_oidc_token", lambda audience="dataforge": "oidc-jwt"
    )
    monkeypatch.setattr(
        fds, "_exchange_for_service_token", lambda b, o: "service-token"
    )
    seen = {}

    def fake_endpoint(
        base_url, bearer, datasource, env_tier="", resource_id="", credential_id=""
    ):
        seen["resource_id"], seen["credential_id"] = resource_id, credential_id
        return {"client_id": "c", "client_secret": "s"}, "cred-1"

    monkeypatch.setattr(fds, "resolve_via_endpoint", fake_endpoint)
    assert (
        fds.main(
            ["--datasource", "powerbi", "--mode", "managed", "--resource-id", "cred-1"]
        )
        == 0
    )
    assert seen == {"resource_id": "", "credential_id": "cred-1"}
    json.loads(capsys.readouterr().out)


def test_oidc_unavailable_is_actionable(monkeypatch, capsys):
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)
    assert fds.main(["--datasource", "postgres", "--resource-id", "r"]) == 1
    err = capsys.readouterr().err
    assert "id-token" in err and "CI-only" in err


def test_oauth_base_urls_api_host_first_with_app_fallback(monkeypatch):
    """API host first (VPN-reachable), app host as the 404 fallback."""
    monkeypatch.delenv("DATAFORGE_OAUTH_BASE_URL", raising=False)
    assert fds._oauth_base_urls("https://api.dataforge.atlan.dev") == [
        "https://api.dataforge.atlan.dev",
        "https://dataforge.atlan.dev",
    ]
    # Explicit override pins one host; non-api hosts have no fallback twin.
    monkeypatch.setenv("DATAFORGE_OAUTH_BASE_URL", "https://oauth.example/")
    assert fds._oauth_base_urls("https://api.dataforge.atlan.dev") == [
        "https://oauth.example"
    ]
    monkeypatch.delenv("DATAFORGE_OAUTH_BASE_URL", raising=False)
    assert fds._oauth_base_urls("https://dataforge.local") == [
        "https://dataforge.local"
    ]


# ── Token-exchange 404 fallback (the deploy-ordering hedge) ───────────────────


class _FakeResponse:
    """Minimal urlopen context manager returning a fixed JSON payload."""

    def __init__(self, payload: dict):
        self._payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._payload


def _exchange_stub(monkeypatch, outcomes):
    """Stub urlopen to play *outcomes* (payload dicts or exceptions) in order,
    recording the requested URLs."""
    urls = []

    def fake_urlopen(req, timeout=0):
        urls.append(req.full_url)
        outcome = outcomes[len(urls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return _FakeResponse(outcome)

    monkeypatch.delenv("DATAFORGE_OAUTH_BASE_URL", raising=False)
    monkeypatch.setattr(fds.urllib.request, "urlopen", fake_urlopen)
    return urls


def test_exchange_falls_back_to_app_host_on_api_404(monkeypatch):
    """api 404 (host doesn't route /oauth yet) -> retry the app host, whose
    success returns its token."""
    urls = _exchange_stub(
        monkeypatch,
        [_http_error(404, b"{}"), {"access_token": "svc-from-app"}],
    )
    token = fds._exchange_for_service_token("https://api.dataforge.atlan.dev", "oidc")
    assert token == "svc-from-app"
    assert urls == [
        "https://api.dataforge.atlan.dev/oauth/token",
        "https://dataforge.atlan.dev/oauth/token",
    ]


def test_exchange_all_candidates_404_raises(monkeypatch):
    """Every candidate 404 -> DataforgeSourceError naming the last HTTP code,
    with the workload-binding hint."""
    urls = _exchange_stub(
        monkeypatch, [_http_error(404, b"{}"), _http_error(404, b"{}")]
    )
    with pytest.raises(fds.DataforgeSourceError, match="HTTP 404"):
        fds._exchange_for_service_token("https://api.dataforge.atlan.dev", "oidc")
    assert urls == [
        "https://api.dataforge.atlan.dev/oauth/token",
        "https://dataforge.atlan.dev/oauth/token",
    ]


def test_exchange_non_404_does_not_fall_back(monkeypatch):
    """A non-404 answer IS the exchange's real answer (bad grant, forbidden) —
    surface it immediately instead of retrying the app host."""
    urls = _exchange_stub(monkeypatch, [_http_error(403, b"{}")])
    with pytest.raises(fds.DataforgeSourceError, match="HTTP 403"):
        fds._exchange_for_service_token("https://api.dataforge.atlan.dev", "oidc")
    assert urls == ["https://api.dataforge.atlan.dev/oauth/token"]


def test_exchange_unexpected_response_shape_raises(monkeypatch):
    """Valid JSON without access_token -> body-free DataforgeSourceError, not a
    raw KeyError traceback."""
    _exchange_stub(monkeypatch, [{"token_type": "bearer"}])
    with pytest.raises(fds.DataforgeSourceError, match="token exchange failed"):
        fds._exchange_for_service_token("https://api.dataforge.atlan.dev", "oidc")


# ── Transient failures (a dropped connection must not fail the job) ────────────

_API = "https://api.dataforge.atlan.dev"
_TOKEN_URL = f"{_API}/oauth/token"


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError("timed out"),
        TimeoutError("read timed out"),
        ConnectionResetError("reset by peer"),
        http.client.IncompleteRead(b""),
        _http_error(502, b"<html>bad gateway</html>"),
        _http_error(503, b""),
        _http_error(504, b""),
    ],
    ids=lambda f: f"{type(f).__name__}{getattr(f, 'code', '')}",
)
def test_exchange_retries_a_transient_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
):
    """The ingress stalled or dropped one connection while the API was healthy:
    the same host answers the next attempt, with no fall-back to the app host."""
    urls = _exchange_stub(monkeypatch, [failure, {"access_token": "svc"}])
    assert fds._exchange_for_service_token(_API, "oidc") == "svc"
    assert urls == [_TOKEN_URL, _TOKEN_URL]
    err = capsys.readouterr().err
    assert "dataforge token exchange failed" in err
    assert "retrying in 2s" in err


def _recorded_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record each backoff, still advancing the clock the suite's sleep moves."""
    waits: list[float] = []
    advance = time.sleep

    def _sleep(seconds: float) -> None:
        waits.append(seconds)
        advance(seconds)

    monkeypatch.setattr(time, "sleep", _sleep)
    return waits


def test_exchange_gives_up_when_the_api_stays_unreachable(
    monkeypatch: pytest.MonkeyPatch,
):
    """An API that stays unreachable still fails with the same named error."""
    urls = _exchange_stub(monkeypatch, [urllib.error.URLError("refused")] * 20)
    with pytest.raises(fds.DataforgeSourceError, match="URLError — is the VPN up"):
        fds._exchange_for_service_token(_API, "oidc")
    assert set(urls) == {_TOKEN_URL}


def test_failures_that_return_at_once_are_retried_past_an_ingress_restart(
    monkeypatch: pytest.MonkeyPatch,
):
    """A refused connection or a 503 costs no time, so a fixed three attempts
    were over in 7s, sooner than an ingress pod restarts. The retries span most
    of the window and stop inside it."""
    waits = _recorded_waits(monkeypatch)
    urls = _exchange_stub(monkeypatch, [ConnectionRefusedError("refused")] * 20)
    with pytest.raises(ConnectionRefusedError):
        fds._read_retrying(urllib.request.Request(_TOKEN_URL), "probe")
    assert 60 <= sum(waits) <= fds.RETRY_WINDOW_SECONDS
    assert len(urls) == len(waits) + 1


def test_a_call_that_stalls_is_not_retried_past_the_window(
    monkeypatch: pytest.MonkeyPatch,
):
    """Each stalled attempt costs the full request timeout, so the same window
    allows only three of them.

    The clock starts at zero and moves only when the code sleeps or a call
    stalls, so each attempt's start time is exact."""
    clock = [0.0]
    attempts: list[float] = []

    def _sleep(seconds: float) -> None:
        clock[0] += seconds

    def stalled(req: urllib.request.Request, timeout: int = 0):
        attempts.append(clock[0])
        if len(attempts) > 10:
            # A loop that ignores the window would otherwise spin forever on
            # this clock; fail with an error pytest.raises does not expect.
            raise AssertionError("retried past the window")
        _sleep(timeout)
        raise TimeoutError("read timed out")

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", _sleep)
    monkeypatch.setattr(urllib.request, "urlopen", stalled)
    with pytest.raises(TimeoutError):
        fds._read_retrying(urllib.request.Request(_TOKEN_URL), "probe")
    # Each attempt stalls for the 30s timeout, then backs off 2s, then 5s. A
    # fourth would start at 30 + 2 + 30 + 5 + 30 + 10 = 107s, past the window.
    assert attempts == [0.0, 32.0, 67.0]
    assert attempts[-1] <= fds.RETRY_WINDOW_SECONDS


def test_exchange_gateway_error_that_persists_names_its_status(
    monkeypatch: pytest.MonkeyPatch,
):
    urls = _exchange_stub(monkeypatch, [_http_error(503, b"")] * 20)
    with pytest.raises(fds.DataforgeSourceError, match="HTTP 503"):
        fds._exchange_for_service_token(_API, "oidc")
    assert len(urls) > 1 and set(urls) == {_TOKEN_URL}


def test_a_connection_that_keeps_dying_mid_response_fails_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """IncompleteRead is not an OSError. Once the retries run out it must still
    end as the named error, from the exchange and from the credentials GET, not
    as a traceback."""
    cut = http.client.IncompleteRead(b"")
    _exchange_stub(monkeypatch, [cut] * 20)
    with pytest.raises(fds.DataforgeSourceError, match="IncompleteRead"):
        fds._exchange_for_service_token(_API, "oidc")

    monkeypatch.setattr(fds, "_github_oidc_token", lambda audience="dataforge": "jwt")
    _exchange_stub(monkeypatch, [{"access_token": "svc"}, *[cut] * 20])
    assert fds.main(["--datasource", "postgres", "--resource-id", "res-1"]) == 1
    captured = capsys.readouterr()
    assert "::error::dataforge credential resolution failed: IncompleteRead" in (
        captured.err
    )
    assert captured.out == ""


def test_main_survives_a_dropped_connection_on_each_dataforge_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """End to end: the token exchange and the credentials GET each lose their
    first connection, and the fetch still resolves. The retry notices go to
    stderr only, so stdout is still exactly the JSON env map the caller parses."""
    monkeypatch.setattr(fds, "_github_oidc_token", lambda audience="dataforge": "jwt")
    dropped = urllib.error.URLError("timed out")
    urls = _exchange_stub(
        monkeypatch,
        [
            dropped,
            {"access_token": "svc"},
            dropped,
            {"fields": {"host": "h"}, "resolved_id": "res-1"},
        ],
    )
    assert fds.main(["--datasource", "postgres", "--resource-id", "res-1"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["E2E_POSTGRES_HOST"] == "h"
    assert captured.err.count("retrying in") == 2
    assert len(urls) == 4


def test_retry_notice_never_carries_the_response_body(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Same rule as the error path: nothing from a response reaches the log."""
    secret = "hunter2-do-not-log"
    _exchange_stub(
        monkeypatch,
        [_http_error(502, f'{{"error": "{secret}"}}'.encode()), {"access_token": "t"}],
    )
    fds._exchange_for_service_token(_API, "oidc")
    assert secret not in capsys.readouterr().err


def test_no_retry_starts_that_cannot_finish_by_the_callers_deadline(monkeypatch):
    urls = _exchange_stub(monkeypatch, [urllib.error.URLError("timed out")] * 3)
    req = urllib.request.Request(_TOKEN_URL)
    with pytest.raises(urllib.error.URLError):
        fds._read_retrying(req, "probe", retry_until=time.monotonic() + 10)
    assert len(urls) == 1


def test_exchange_hands_the_callers_deadline_to_the_retry(
    monkeypatch: pytest.MonkeyPatch,
):
    """The wake exchanges its token before its wait starts, so the exchange must
    stop retrying at the job deadline it is given."""
    urls = _exchange_stub(monkeypatch, [urllib.error.URLError("timed out")] * 3)
    with pytest.raises(fds.DataforgeSourceError, match="URLError"):
        fds._exchange_for_service_token(_API, "oidc", retry_until=time.monotonic() + 10)
    assert urls == [_TOKEN_URL]


def test_backoff_grows_then_holds_at_its_last_step(monkeypatch: pytest.MonkeyPatch):
    waits = _recorded_waits(monkeypatch)
    _exchange_stub(monkeypatch, [urllib.error.URLError("timed out")] * 20)
    with pytest.raises(urllib.error.URLError):
        fds._read_retrying(urllib.request.Request(_TOKEN_URL), "probe")
    steps = list(fds.RETRY_BACKOFF_SECONDS)
    assert waits[: len(steps)] == steps
    assert len(waits) > len(steps)
    assert set(waits[len(steps) :]) == {steps[-1]}


# ── Endpoint response-shape validation ─────────────────────────────────────────


def _endpoint_doc_stub(monkeypatch, doc):
    monkeypatch.setattr(fds, "_http_get", lambda url, bearer: doc)


def test_endpoint_rejects_top_level_json_list(monkeypatch):
    """Valid JSON of the wrong shape must not escape as a raw AttributeError —
    it collapses into a fixed, body-free DataforgeSourceError."""
    _endpoint_doc_stub(monkeypatch, ["not", "a", "dict"])
    with pytest.raises(fds.DataforgeSourceError, match="unexpected response shape"):
        fds.resolve_via_endpoint("https://b", "k", "postgres")


def test_endpoint_rejects_list_fields(monkeypatch):
    _endpoint_doc_stub(monkeypatch, {"fields": ["host", "port"]})
    with pytest.raises(fds.DataforgeSourceError, match="unexpected response shape"):
        fds.resolve_via_endpoint("https://b", "k", "postgres")


def test_endpoint_rejects_non_list_mandatory_missing(monkeypatch):
    _endpoint_doc_stub(
        monkeypatch, {"fields": {"host": "h"}, "mandatory_missing": "password"}
    )
    with pytest.raises(fds.DataforgeSourceError, match="unexpected response shape"):
        fds.resolve_via_endpoint("https://b", "k", "postgres")


def test_endpoint_rejects_non_string_mandatory_missing_items(monkeypatch):
    _endpoint_doc_stub(
        monkeypatch, {"fields": {"host": "h"}, "mandatory_missing": [{"f": 1}]}
    )
    with pytest.raises(fds.DataforgeSourceError, match="unexpected response shape"):
        fds.resolve_via_endpoint("https://b", "k", "postgres")


def test_endpoint_accepts_missing_optional_keys(monkeypatch):
    """Absent optional keys are fine — only present-but-wrong-typed keys fail."""
    _endpoint_doc_stub(monkeypatch, {"fields": {"host": "h"}})
    fields, resolved_id = fds.resolve_via_endpoint("https://b", "k", "postgres")
    assert fields == {"host": "h"}
    assert resolved_id == ""
