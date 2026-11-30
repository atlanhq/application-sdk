"""Tests for .github/scripts/_gh_refs.py — the one ref transport (FND-2674, FND-4925).

Two things are pinned here that the per-caller suites cannot pin.

The first is that there is only ONE copy. `_gh_refs` was extracted from the
tenant lease for the DataForge refcount, and the extraction dropped the
FND-702 rate-limit/permission split on the way out — reintroducing verbatim the
conflation that lets a lease disable itself under contention, caught in review
rather than by a test. A copy is the failure mode, so the copy count is what gets
asserted.

The second is the handful of places where the two copies had DRIFTED and had to
be reconciled onto one answer. Those are the points where a reader would
reasonably expect either behaviour, so each one says which was chosen and why.
"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from _gh_refs import (
    Holder,
    TransportError,
    _timestamp,
    gh_request,
    holder_is_live,
    read_ref_target,
    slug,
)

_SCRIPTS = Path(__file__).resolve().parent.parent
REPO = "atlanhq/atlan-example-app"

#: The transport's defining functions. A module that declares one of these at top
#: level is a second implementation, whatever it is named.
_TRANSPORT_FUNCTIONS = frozenset(
    {"gh_request", "_parse_http", "_rate_limited", "holder_is_live", "_retry_after"}
)

#: Modules allowed to carry their own copy, each with the reason it is not simply
#: an import. Empty: the last one, the `e2e-dispatch` claim guard, imports the
#: transport since FND-4925 — its opposite failure posture is served by catching
#: `TransportError` rather than by a copy that raises something else. (The
#: connector-side recheck under .github/actions/ is a GET-only copy too, but it
#: ships to connector repos where nothing here can be imported, and it is not in
#: the directory this globs.)
_KNOWN_COPIES: set[str] = set()


def _top_level_functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_the_ref_transport_has_exactly_one_definition() -> None:
    """A second copy is how the FND-702 split got dropped. Import it instead."""
    offenders = sorted(
        path.name
        for path in _SCRIPTS.glob("*.py")
        if path.name not in {"_gh_refs.py"} | _KNOWN_COPIES
        and _top_level_functions(path) & _TRANSPORT_FUNCTIONS
    )
    assert not offenders, (
        f"{', '.join(offenders)} define(s) the ref transport rather than importing "
        "_gh_refs. Two copies is how the rate-limit/permission split (FND-702) got "
        "dropped from one of them; add to _KNOWN_COPIES only with the reason a "
        "shared implementation cannot serve it."
    )


def test_the_lease_imports_the_transport_rather_than_defining_it() -> None:
    """The lease is the copy FND-2674 removed, so it is asserted by name — a
    revert that re-inlines the transport must not be able to pass."""
    lease = _SCRIPTS / "e2e_tenant_lease.py"
    assert not _top_level_functions(lease) & _TRANSPORT_FUNCTIONS
    assert "from _gh_refs import" in lease.read_text(encoding="utf-8")


def test_the_dispatch_guard_imports_the_transport_rather_than_defining_it() -> None:
    """The third copy, removed by FND-4925. Its slug had kept "." after this
    module dropped it, and its retries were silent where this one warns — the
    drift a single copy exists to prevent. Asserted by name for the same reason
    as the lease."""
    guard = _SCRIPTS / "e2e_dispatch_guard.py"
    defined = _top_level_functions(guard)
    assert not defined & (_TRANSPORT_FUNCTIONS | {"slug", "delete_ref", "run"})
    assert "from _gh_refs import" in guard.read_text(encoding="utf-8")


# --- TransportError: one type, two postures ---------------------------------


def test_a_transport_error_still_fails_a_caller_that_ignores_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lease and the refcount never catch it, and must fail exactly as they
    did when this raised a bare ``SystemExit``: same type, same ``::error::``
    line as the exit message."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    with pytest.raises(SystemExit) as raised:
        gh_request("GET", f"repos/{REPO}/git/ref/x")

    assert isinstance(raised.value, TransportError)
    assert raised.value.code == "::error::GH_TOKEN (or GITHUB_TOKEN) must be set"


def test_a_transport_error_reads_as_its_bare_reason() -> None:
    """The dispatch guard quotes it inside its own ``::warning::`` line, where a
    nested ``::error::`` prefix would be noise."""
    assert str(TransportError("curl failed")) == "curl failed"


@pytest.mark.parametrize("stdout", ["no blank line here", "garbage\n\n{}"])
def test_an_unparseable_answer_is_a_transport_error(
    monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    monkeypatch.setenv("GH_TOKEN", "x")
    monkeypatch.setattr(
        "_gh_refs.run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, stdout, ""),
    )

    with pytest.raises(TransportError):
        gh_request("GET", f"repos/{REPO}/git/ref/x")


# --- the reconciled points -------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["ci/e2e cratedb.2n", "openapi", "aws", "", "My App/Name", "a..b", "thing.lock"],
)
def test_slug_is_the_key_both_callers_already_use(value: str) -> None:
    """The two copies disagreed about ".", and the narrower set won because it
    renames nothing: the DataForge pin id contains a dot, no app or cloud name
    does, so dropping "." leaves both sides' live ref names byte-identical.
    Keeping it would have moved the refcount's prefix under in-flight runs.

    Asserted as properties rather than as a table of outputs, because what has to
    hold is that the result is a legal single ref component.
    """
    result = slug(value)
    assert result
    assert ".." not in result
    assert not result.endswith(".lock")
    assert not result.startswith("-")
    assert "/" not in result
    assert result == result.lower()


def test_slug_keeps_the_dotted_dataforge_pin_id_as_it_is_today() -> None:
    # The one live key that the "." decision actually moved. Pinned as a literal
    # so a widened char set cannot silently re-point the refcount's prefix.
    assert slug("ci/e2e cratedb.2n") == "ci-e2e-cratedb-2n"


def test_a_naive_timestamp_is_read_as_utc_not_runner_local() -> None:
    """The runner can be in any zone. Reading a UTC instant as local shifts the
    run's start by hours, in the direction that makes a hold look LONGER than it
    was — which is the direction that breaks a live holder."""
    assert _timestamp("2026-01-01T00:00:00") == _timestamp("2026-01-01T00:00:00Z")


def test_an_epoch_number_is_accepted_too() -> None:
    assert _timestamp(1700000000) == 1700000000.0


@pytest.mark.parametrize("value", ["", "not-a-date", None, True, {}])
def test_an_unparseable_timestamp_is_no_timestamp(value: object) -> None:
    assert _timestamp(value) is None


class _FakeHTTP:
    """Replays curl-shaped answers, keyed by a fragment of the URL."""

    def __init__(self, routes: dict[str, tuple[int, object]]) -> None:
        self.routes = routes

    def __call__(self, cmd: list[str], **kwargs: Any) -> "_Completed":
        url = cmd[-1]
        for fragment, (status, body) in self.routes.items():
            if fragment in url:
                payload = "" if body is None else json.dumps(body)
                return _Completed(f"HTTP/2 {status}\r\n\r\n{payload}")
        raise AssertionError(f"unstubbed request: {url}")


class _Completed:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout
        self.returncode = 0
        self.stderr = ""


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GH_TOKEN", "x")

    def install(routes: dict[str, tuple[int, object]]) -> None:
        monkeypatch.setattr("_gh_refs.run", _FakeHTTP(routes))

    return install


def test_a_run_with_no_created_at_is_left_alone_by_the_ttl(http, capsys) -> None:
    """The stricter of the two variants, taken from the lease.

    A run object with no created_at should never happen, so it means something
    changed underneath us — and the TTL cannot be evaluated without it, because
    there is nothing to sanity-check the holder's own clock against. Applying the
    TTL anyway would break a LIVE holder on a malformed API answer; skipping it
    costs a waiter one more poll.
    """
    http({"/actions/runs/": (200, {"status": "in_progress"})})
    holder = Holder(run_id=7, attempt=1, acquired_at=0.0)
    assert holder_is_live(REPO, holder, ttl_seconds=60, now=1e9) is True
    assert "breaking it" not in capsys.readouterr().out


def test_the_ttl_still_breaks_a_hold_past_it(http) -> None:
    http({"/actions/runs/": (200, {"status": "in_progress", "created_at": 1000.0})})
    holder = Holder(run_id=7, attempt=1, acquired_at=2000.0)
    assert holder_is_live(REPO, holder, ttl_seconds=60, now=3000.0) is False


def test_an_acquisition_before_its_own_run_is_not_trusted(http) -> None:
    # A clock far out of step would otherwise report an enormous hold and break a
    # live holder's lease on the very first poll.
    http(
        {
            "/actions/runs/": (
                200,
                {"status": "in_progress", "created_at": "2026-01-01T00:00:00Z"},
            )
        }
    )
    holder = Holder(run_id=7, attempt=1, acquired_at=0.0)
    assert holder_is_live(REPO, holder, ttl_seconds=1, now=1e9) is True


class _RecordingHTTP(_FakeHTTP):
    """Also records each request's URL and the token it was sent with."""

    def __init__(self, routes: dict[str, tuple[int, object]]) -> None:
        super().__init__(routes)
        self.sent: list[tuple[str, str]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> Any:
        self.sent.append((cmd[-1], str(kwargs.get("input", ""))))
        return super().__call__(cmd)


def test_a_holder_from_another_repo_is_read_there_with_the_runs_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FND-5377: a lease shared by several repos' runs."""
    monkeypatch.setenv("GH_TOKEN", "lease-token")
    monkeypatch.setenv("GH_RUNS_TOKEN", "runs-token")
    fake = _RecordingHTTP({"/actions/runs/": (200, {"status": "completed"})})
    monkeypatch.setattr("_gh_refs.run", fake)
    holder = Holder(run_id=7, attempt=1, acquired_at=None, repo="atlanhq/other-app")

    assert holder_is_live(REPO, holder, ttl_seconds=0, now=0.0) is False
    [(url, config)] = fake.sent
    assert url.endswith("repos/atlanhq/other-app/actions/runs/7")
    assert "runs-token" in config
    assert "lease-token" not in config


@pytest.mark.parametrize(("now", "live"), [(100.0, True), (1e9, False)])
def test_a_holder_from_another_repo_without_the_runs_token_waits_for_the_ttl(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    now: float,
    live: bool,
) -> None:
    """Unreadable is not deleted, but a crashed holder still expires."""
    monkeypatch.setenv("GH_TOKEN", "lease-token")
    monkeypatch.delenv("GH_RUNS_TOKEN", raising=False)
    fake = _RecordingHTTP({})
    monkeypatch.setattr("_gh_refs.run", fake)
    holder = Holder(run_id=7, attempt=1, acquired_at=0.0, repo="atlanhq/other-app")

    assert holder_is_live(REPO, holder, ttl_seconds=3600, now=now) is live
    assert fake.sent == []
    assert "GH_RUNS_TOKEN is not set" in capsys.readouterr().out


@pytest.mark.parametrize(("now", "live"), [(100.0, True), (1e9, False)])
def test_a_404_from_the_runs_token_waits_for_the_ttl(
    monkeypatch: pytest.MonkeyPatch, now: float, live: bool
) -> None:
    """The runs token covers only common-app-server's hosted repos, so a 404
    can mean the token cannot see the holder's repo, not that the run is gone."""
    monkeypatch.setenv("GH_TOKEN", "lease-token")
    monkeypatch.setenv("GH_RUNS_TOKEN", "runs-token")
    fake = _RecordingHTTP({"/actions/runs/": (404, {"message": "Not Found"})})
    monkeypatch.setattr("_gh_refs.run", fake)
    holder = Holder(run_id=7, attempt=1, acquired_at=0.0, repo="atlanhq/other-app")

    assert holder_is_live(REPO, holder, ttl_seconds=3600, now=now) is live


def test_an_unreadable_holder_with_no_ttl_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "lease-token")
    monkeypatch.delenv("GH_RUNS_TOKEN", raising=False)
    monkeypatch.setattr("_gh_refs.run", _RecordingHTTP({}))
    for holder, ttl in (
        (Holder(7, 1, acquired_at=None, repo="atlanhq/other-app"), 3600),
        (Holder(7, 1, acquired_at=0.0, repo="atlanhq/other-app"), 0),
    ):
        assert holder_is_live(REPO, holder, ttl_seconds=ttl, now=1e9) is True


def test_a_holder_from_this_repo_keeps_the_jobs_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "lease-token")
    monkeypatch.setenv("GH_RUNS_TOKEN", "runs-token")
    fake = _RecordingHTTP({"/actions/runs/": (404, {"message": "Not Found"})})
    monkeypatch.setattr("_gh_refs.run", fake)
    for holder in (
        Holder(run_id=7, attempt=1, acquired_at=None),
        Holder(run_id=7, attempt=1, acquired_at=None, repo=REPO),
    ):
        assert holder_is_live(REPO, holder, ttl_seconds=0, now=0.0) is False
    assert all(
        f"repos/{REPO}/" in url and "lease-token" in config for url, config in fake.sent
    )


def test_the_run_url_names_the_holders_own_repo() -> None:
    assert Holder(7, 1, None, repo="atlanhq/other-app").run_url(REPO) == (
        "https://github.com/atlanhq/other-app/actions/runs/7"
    )
    assert (
        Holder(7, 1, None).run_url(REPO) == f"https://github.com/{REPO}/actions/runs/7"
    )


def test_read_ref_target_reports_an_absent_ref_as_unheld(http) -> None:
    http({"/git/ref/": (404, {"message": "Not Found"})})
    assert read_ref_target(REPO, "refs/thing/holder") is None


def test_read_ref_target_returns_the_sha_a_ref_points_at(http) -> None:
    http({"/git/ref/": (200, {"object": {"sha": "b" * 40, "type": "blob"}})})
    assert read_ref_target(REPO, "refs/thing/holder") == "b" * 40


def test_read_ref_target_reads_an_unreadable_ref_as_unheld(http) -> None:
    """None conflates "nobody holds it" with "we could not tell" on purpose: for a
    caller racing a CAS both mean "try the CAS", and the CAS is the authority.

    A 4xx rather than a 5xx so the transport's own retry budget (which sleeps)
    stays out of it; the branch under test is the same either way."""
    http({"/git/ref/": (403, {"message": "Resource not accessible by integration"})})
    assert read_ref_target(REPO, "refs/thing/holder") is None


# --- The token never goes on argv (FND-4899) ---------------------------------
#
# Every curl-based GitHub client in this tree feeds the bearer token on stdin
# (`-K -`), because an argv token is readable from the process table by anything
# else on the runner for the life of the request. Two pollers did not, and the
# fix routed both through `gh_request`. These pin the transport's half of that.


def _ok(cmd, **kwargs) -> subprocess.CompletedProcess:
    _ok.calls.append((cmd, kwargs))  # pyright: ignore[reportFunctionMemberAccess]
    return subprocess.CompletedProcess(cmd, 0, 'HTTP/2 304 x\nETag: "v2"\n\n', "")


def test_extra_headers_are_sent_and_the_status_comes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "ghs_token-value")
    _ok.calls = []  # pyright: ignore[reportFunctionMemberAccess]
    monkeypatch.setattr("_gh_refs.run", _ok)

    response = gh_request("GET", "some/path", headers={"If-None-Match": '"v1"'})

    assert response.status == 304
    assert response.headers["etag"] == '"v2"'
    cmd, kwargs = _ok.calls[0]  # pyright: ignore[reportFunctionMemberAccess, reportUnknownMemberType]
    assert 'If-None-Match: "v1"' in cmd
    assert not any("ghs_token-value" in part for part in cmd)
    assert "ghs_token-value" in kwargs["input"]


@pytest.mark.parametrize("name", ["Authorization", "authorization", " AUTHORIZATION "])
def test_an_authorization_header_is_refused_not_put_on_argv(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """``headers`` go on argv. Accepting a credential there would undo the one
    property the transport exists to keep, so it is refused before curl runs."""
    monkeypatch.setenv("GH_TOKEN", "ghs_token-value")
    _ok.calls = []  # pyright: ignore[reportFunctionMemberAccess]
    monkeypatch.setattr("_gh_refs.run", _ok)

    with pytest.raises(ValueError, match="argv"):
        gh_request("GET", "some/path", headers={name: "Bearer other-token"})
    assert _ok.calls == []  # pyright: ignore[reportFunctionMemberAccess, reportUnknownMemberType]


def _argv_bearer_literals(path: Path) -> list[int]:
    """Lines of string literals that START with an ``Authorization:`` header line
    — the shape of a curl ``-H`` argument, whatever the scheme and however the
    rest is concatenated on (``"Authorization: " + f"Bearer {token}"`` starts a
    literal with it too). The stdin form is a curl config line
    (``header = "Authorization: ..."``), which does not start that way, and an
    in-process client passes a dict key ``"Authorization"`` with no colon and the
    value separately, which does not match either."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) and node.values:
            first = node.values[0]
            text = first.value if isinstance(first, ast.Constant) else ""
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        else:
            continue
        if isinstance(text, str) and text.lstrip().lower().startswith("authorization:"):
            lines.append(node.lineno)
    # An f-string and the literal that opens it both match; report the line once.
    return sorted(set(lines))


@pytest.mark.parametrize(
    "source",
    [
        'cmd = ["-H", f"Authorization: Bearer {token}"]',
        'cmd = ["-H", "Authorization: " + f"Bearer {token}"]',
        'cmd = ["-H", "Authorization: Bearer " + token]',
        'cmd = ["-H", "Authorization: token %s" % token]',
    ],
)
def test_the_guard_catches_an_argv_header_however_it_is_built(
    tmp_path: Path, source: str
) -> None:
    script = tmp_path / "offender.py"
    script.write_text(f"token = 'x'\n{source}\n", encoding="utf-8")
    assert _argv_bearer_literals(script) == [2]


@pytest.mark.parametrize(
    "source",
    [
        """config = f'header = "Authorization: Bearer {token}"\\n'""",
        'headers = {"Authorization": f"Bearer {token}"}',
        'request.add_header("Authorization", f"Bearer {token}")',
    ],
)
def test_the_guard_leaves_stdin_and_in_process_headers_alone(
    tmp_path: Path, source: str
) -> None:
    script = tmp_path / "fine.py"
    script.write_text(f"token = 'x'\n{source}\n", encoding="utf-8")
    assert _argv_bearer_literals(script) == []


#: Scripts whose header line is built for somewhere other than argv, each with
#: where it goes. Add one only with that reason: the guard cannot see where a
#: string ends up, only how it is shaped.
_HEADER_LINES_NOT_ON_ARGV = {
    # git's http.extraheader, passed as GIT_CONFIG_VALUE_0 in the environment.
    "resync_approval_conditions.py",
}


def test_no_script_builds_a_bearer_header_for_argv() -> None:
    """A rule the tree states five times was applied in three places. This makes
    the fourth and fifth the same as the first three: send it through
    ``gh_request``, or feed the header on stdin."""
    offenders = {
        path.name: lines
        for path in sorted(_SCRIPTS.glob("*.py"))
        if path.name not in _HEADER_LINES_NOT_ON_ARGV
        and (lines := _argv_bearer_literals(path))
    }
    assert not offenders, (
        f"{offenders} build an 'Authorization: ...' header line, the shape of a "
        "curl -H argument, which puts the token on argv. Call "
        "_gh_refs.gh_request instead (it feeds the token with -K -). If the line "
        "genuinely goes somewhere else, add the script to "
        "_HEADER_LINES_NOT_ON_ARGV with where."
    )
