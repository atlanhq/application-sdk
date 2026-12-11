"""Tests for .github/scripts/dataforge_source_lifecycle.py.

Two seams are stubbed:
  * the GitHub-ref transport (`_gh_refs.run`, the curl seam) — a FakeHTTP that
    replays curl-shaped responses, so 422 "already exists", 404, and the non-2xx
    listing failures are exercised through the real parser;
  * the DataForge lifecycle calls (state read, resume, pause) + the OIDC exchange
    — monkeypatched module functions, so a test drives the
    resume→RESUMING→PROVISIONED readiness sequence as a queue of statuses.

The point of the suite is the CROSS-RUN refcount and its FAIL-SAFE direction: a
run must not pause the shared pin while another live run holds it, must reap a
cancelled run's abandoned holder, and — the addition after Chris's review — must
leave the source AWAKE when the holder listing itself fails, never read that as
"no holders" and pause.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path

import pytest
import yaml

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent

import dataforge_source_lifecycle as dfl  # noqa: E402
from _gh_refs import RefListError  # noqa: E402
from dataforge_source_lifecycle import (  # noqa: E402
    DataforgeLifecycleError,
    DataforgeUnreachableError,
    Outcome,
    _parse_holder_name,
    create_holder,
    holder_ref,
    list_holders,
    pause_source,
    slug,
    wake,
)

REPO = "atlanhq/atlan-documentdb-app"
RID = "cratedb-ci-instance-uuid"
BASE = "https://api.dataforge.atlan.dev"


# --- fake GitHub HTTP client (the _gh_refs.run seam) -----------------------


class FakeHTTP:
    """Records requests and replays queued curl-shaped responses, keyed by
    (method, path-fragment). Unmatched calls raise rather than answer 200."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[tuple]] = {}
        self.calls: list[tuple[str, str]] = []
        self.payloads: list[dict] = []

    def route(self, method: str, contains: str, *responses: tuple) -> None:
        self.routes[(method, contains)] = list(responses)

    def __call__(self, cmd: list[str], **kwargs):
        method = cmd[cmd.index("-X") + 1]
        url = cmd[-1]
        self.calls.append((method, url))
        if "-d" in cmd:
            self.payloads.append(json.loads(cmd[cmd.index("-d") + 1]))
        for (route_method, contains), responses in self.routes.items():
            if route_method != method or contains not in url:
                continue
            entry = responses[0] if len(responses) == 1 else responses.pop(0)
            status, body = entry[0], entry[1]
            headers = entry[2] if len(entry) > 2 else {}
            header_lines = "".join(f"\r\n{k}: {v}" for k, v in headers.items())
            payload = "" if body is None else json.dumps(body)
            return _completed(f"HTTP/2 {status}{header_lines}\r\n\r\n{payload}")
        raise AssertionError(f"unstubbed request: {method} {url}")

    def count(self, method: str, contains: str) -> int:
        return len([c for c in self.calls if c[0] == method and contains in c[1]])


class _completed:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = "") -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> FakeHTTP:
    monkeypatch.setenv("GH_TOKEN", "x")
    fake = FakeHTTP()
    monkeypatch.setattr("_gh_refs.run", fake)
    return fake


def _holder_blob(run_id: int, attempt: int = 1, acquired_at: float | None = 1000.0):
    record = {"run_id": run_id, "attempt": attempt}
    if acquired_at is not None:
        record["acquired_at"] = acquired_at
    return {"content": base64.b64encode(json.dumps(record).encode()).decode()}


def _matching_ref(run_id: int, attempt: int = 1, sha: str = "s"):
    return {
        "ref": f"{dfl.holder_prefix(RID)}/{run_id}-{attempt}",
        "object": {"sha": sha, "type": "blob"},
    }


# --- fake DataForge lifecycle (urllib functions + OIDC exchange) -----------


@pytest.fixture
def df(monkeypatch: pytest.MonkeyPatch):
    """Stub the DataForge calls. `statuses` is a queue the state read pops;
    `resumed`/`paused` record the mutating calls."""

    state = {"statuses": ["PAUSED"], "resumed": 0, "paused": 0, "expected_wake": 0}

    def _status(base, token, rid, **_k):
        q = state["statuses"]
        return q.pop(0) if len(q) > 1 else q[0]

    monkeypatch.setattr(dfl, "service_token", lambda base, **_k: "svc")
    monkeypatch.setattr(dfl, "resource_status", _status)
    monkeypatch.setattr(
        dfl,
        "read_resource",
        lambda b, t, r, **_k: dfl.ResourceState(
            _status(b, t, r), state["expected_wake"]
        ),
    )
    monkeypatch.setattr(
        dfl,
        "resume_resource",
        lambda b, t, r, **_k: state.__setitem__("resumed", state["resumed"] + 1),
    )
    monkeypatch.setattr(
        dfl,
        "pause_resource",
        lambda b, t, r: state.__setitem__("paused", state["paused"] + 1),
    )
    return state


# --- pure helpers ----------------------------------------------------------


def test_scope_requests_both_lifecycle_and_read():
    assert set(dfl.LIFECYCLE_SCOPE.split()) == {"resource:lifecycle", "resource:read"}


def test_slug_and_holder_ref():
    assert slug("ci/e2e cratedb.2n") == "ci-e2e-cratedb-2n"
    assert holder_ref(RID, 42, 2) == f"{dfl.holder_prefix(RID)}/42-2"
    assert _parse_holder_name("42-2") == (42, 2)
    assert _parse_holder_name("not-a-run") == (None, 0)


# --- create_holder ---------------------------------------------------------


def _stub_holder_create(http: FakeHTTP) -> None:
    http.route("POST", "/git/blobs", (201, {"sha": "abc"}))
    http.route("POST", "/git/refs", (201, {"ref": holder_ref(RID, 1, 1)}))


def test_create_holder_writes_blob_then_ref(http: FakeHTTP):
    _stub_holder_create(http)
    assert create_holder(REPO, RID, 1, 1) == Outcome.CREATED
    assert http.payloads[-1] == {"ref": holder_ref(RID, 1, 1), "sha": "abc"}


def test_create_holder_idempotent_on_own_rerun(http: FakeHTTP):
    http.route("POST", "/git/blobs", (201, {"sha": "abc"}))
    http.route("POST", "/git/refs", (422, {"message": "Reference already exists"}))
    assert create_holder(REPO, RID, 1, 1) == Outcome.HELD


def test_create_holder_names_missing_write_permission(http: FakeHTTP):
    http.route("POST", "/git/blobs", (403, {"message": "Resource not accessible"}))
    with pytest.raises(DataforgeLifecycleError, match="contents: write"):
        create_holder(REPO, RID, 1, 1)


# --- list_holders + the fail-safe (Chris review #2 / Copilot #1) -----------


def test_list_holders_parses_refs_and_records(http: FakeHTTP):
    http.route(
        "GET", "/git/matching-refs/", (200, [_matching_ref(7), _matching_ref(9)])
    )
    http.route("GET", "/git/blobs/", (200, _holder_blob(7)), (200, _holder_blob(9)))
    holders = list_holders(REPO, RID)
    assert {h.run_id for h in holders} == {7, 9}
    assert all(h.acquired_at == 1000.0 for h in holders)


def test_list_holders_empty_on_404(http: FakeHTTP):
    http.route("GET", "/git/matching-refs/", (404, {"message": "Not Found"}))
    assert list_holders(REPO, RID) == []


@pytest.mark.parametrize("status", [403, 429, 500])
def test_list_holders_raises_on_api_failure_not_empty(http: FakeHTTP, status: int):
    # The failure this job exists to prevent: a non-404 listing error must NOT
    # read as "no holders". It raises so pause_source can leave the source awake.
    http.route("GET", "/git/matching-refs/", (status, {"message": "boom"}))
    with pytest.raises(RefListError):
        list_holders(REPO, RID)


# --- pause (the refcount) --------------------------------------------------


def test_pause_pauses_when_no_other_holder(http: FakeHTTP, df):
    http.route("DELETE", "/git/refs/", (204, None))
    http.route("GET", "/git/matching-refs/", (200, [_matching_ref(1)]))
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)))
    df["statuses"] = ["PROVISIONED"]
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.PAUSED
    )
    assert df["paused"] == 1


def test_pause_defers_to_a_holder_that_arrives_mid_decision(http: FakeHTTP, df):
    """The TOCTOU window: a token exchange and a state read separate the holder
    listing from the pause, and wake registers its holder BEFORE it resumes. A
    run that appears in that window is about to use the source, so the pause must
    see it on the re-check and stand down."""
    http.route("DELETE", "/git/refs/", (204, None))
    http.route(
        "GET",
        "/git/matching-refs/",
        (200, [_matching_ref(1)]),  # deciding: only us
        (200, [_matching_ref(1), _matching_ref(9)]),  # re-check: run 9 arrived
    )
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)), (200, _holder_blob(9)))
    df["statuses"] = ["PROVISIONED"]
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.KEPT_AWAKE
    )
    assert df["paused"] == 0


def test_pause_recheck_ignores_a_holder_it_already_weighed(http: FakeHTTP, df):
    """The re-check compares against the holders already weighed, not "any
    holder", so a reap whose DELETE failed cannot wedge the pause off forever —
    run 9 is dead, was reaped, and still comes back in the second listing."""
    http.route("DELETE", "/git/refs/", (204, None), (500, None))  # reap delete fails
    http.route(
        "GET",
        "/git/matching-refs/",
        (200, [_matching_ref(1), _matching_ref(9)]),
        (200, [_matching_ref(1), _matching_ref(9)]),  # the stale ref survives
    )
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)), (200, _holder_blob(9)))
    http.route("GET", "/actions/runs/9", (200, {"status": "completed"}))
    df["statuses"] = ["PROVISIONED"]
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.PAUSED
    )
    assert df["paused"] == 1


def test_pause_kept_awake_when_the_recheck_listing_fails(http: FakeHTTP, df):
    """A failed re-check errs the same way as a failed first listing: awake."""
    http.route("DELETE", "/git/refs/", (204, None))
    http.route(
        "GET",
        "/git/matching-refs/",
        (200, [_matching_ref(1)]),
        (403, {"message": "rate limited"}),
    )
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)))
    df["statuses"] = ["PROVISIONED"]
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.KEPT_AWAKE
    )
    assert df["paused"] == 0


def test_pause_kept_awake_when_other_run_live(http: FakeHTTP, df):
    http.route("DELETE", "/git/refs/", (204, None))
    http.route(
        "GET", "/git/matching-refs/", (200, [_matching_ref(1), _matching_ref(9)])
    )
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)), (200, _holder_blob(9)))
    http.route("GET", "/actions/runs/9", (200, {"status": "in_progress"}))
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.KEPT_AWAKE
    )
    assert df["paused"] == 0


def test_pause_reaps_abandoned_holder_then_pauses(http: FakeHTTP, df):
    http.route("DELETE", "/git/refs/", (204, None), (204, None))
    http.route(
        "GET", "/git/matching-refs/", (200, [_matching_ref(1), _matching_ref(9)])
    )
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)), (200, _holder_blob(9)))
    http.route("GET", "/actions/runs/9", (200, {"status": "completed"}))  # dead
    df["statuses"] = ["PROVISIONED"]
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.PAUSED
    )
    assert df["paused"] == 1
    assert http.count("DELETE", "/git/refs/") == 2  # my ref + the reaped one


def test_pause_kept_awake_when_listing_fails(http: FakeHTTP, df):
    # Chris #2 / Copilot #2: a listing failure must leave the source awake, never
    # pause under a live run. No pause call is made.
    http.route("DELETE", "/git/refs/", (204, None))
    http.route("GET", "/git/matching-refs/", (500, {"message": "server error"}))
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.KEPT_AWAKE
    )
    assert df["paused"] == 0


def test_pause_noops_when_already_paused(http: FakeHTTP, df):
    http.route("DELETE", "/git/refs/", (204, None))
    http.route("GET", "/git/matching-refs/", (200, [_matching_ref(1)]))
    http.route("GET", "/git/blobs/", (200, _holder_blob(1)))
    df["statuses"] = ["PAUSED"]
    assert (
        pause_source(BASE, RID, REPO, 1, 1, ttl_seconds=16200, now=2000.0)
        == Outcome.ALREADY
    )
    assert df["paused"] == 0


# --- wake ------------------------------------------------------------------


def test_wake_resumes_a_paused_source_then_polls_ready(http: FakeHTTP, df):
    _stub_holder_create(http)
    df["statuses"] = ["PAUSED", "RESUMING", "PROVISIONED"]
    assert (
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=1,
            sleep=lambda _: None,
        )
        == Outcome.READY
    )
    assert df["resumed"] == 1
    assert http.count("POST", "/git/refs") == 1  # holder created before resume


def test_wake_skips_resume_when_already_provisioned(http: FakeHTTP, df):
    _stub_holder_create(http)
    df["statuses"] = ["PROVISIONED"]
    assert (
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=1,
            sleep=lambda _: None,
        )
        == Outcome.READY
    )
    assert df["resumed"] == 0


def test_wake_waits_through_pausing_then_resumes_only_from_paused(http: FakeHTTP, df):
    _stub_holder_create(http)
    df["statuses"] = ["PAUSING", "PAUSED", "RESUMING", "PROVISIONED"]
    assert (
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=1,
            sleep=lambda _: None,
        )
        == Outcome.READY
    )
    assert df["resumed"] == 1  # only after PAUSING settled to PAUSED


def test_wake_tolerates_concurrent_resume(http: FakeHTTP, df, monkeypatch):
    _stub_holder_create(http)
    df["statuses"] = ["PAUSED", "RESUMING", "PROVISIONED"]
    monkeypatch.setattr(
        dfl,
        "resume_resource",
        lambda b, t, r, **_k: (_ for _ in ()).throw(
            DataforgeLifecycleError(
                "dataforge POST .../resume failed: HTTP 409 (conflict)"
            )
        ),
    )
    assert (
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=1,
            sleep=lambda _: None,
        )
        == Outcome.READY
    )


def test_wake_reraises_when_resume_fails_and_still_paused(
    http: FakeHTTP, df, monkeypatch
):
    _stub_holder_create(http)
    df["statuses"] = ["PAUSED"]  # stays PAUSED on re-read
    monkeypatch.setattr(
        dfl,
        "resume_resource",
        lambda b, t, r, **_k: (_ for _ in ()).throw(
            DataforgeLifecycleError(
                "dataforge POST .../resume failed: HTTP 403 (forbidden)"
            )
        ),
    )
    with pytest.raises(DataforgeLifecycleError, match="forbidden"):
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=1,
            sleep=lambda _: None,
        )


def test_wake_fails_named_on_terminal_state(http: FakeHTTP, df):
    _stub_holder_create(http)
    df["statuses"] = ["FAILED"]
    with pytest.raises(DataforgeLifecycleError, match="cannot be woken"):
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=1,
            sleep=lambda _: None,
        )


def test_wake_times_out_with_named_error(http: FakeHTTP, df):
    _stub_holder_create(http)
    df["statuses"] = ["RESUMING"]
    with pytest.raises(DataforgeLifecycleError, match="did not reach PROVISIONED"):
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=0,
            poll_seconds=0,
            sleep=lambda _: None,
        )


@pytest.mark.parametrize(
    ("timeout", "expected", "want"),
    [
        (600, 0, 600),  # a resource: unchanged
        (600, 900, 1200),  # a slow external source: widened to expected + margin
        (600, 60, 600),  # never narrowed
        (600, 4000, dfl.MAX_READY_SECONDS),  # capped below the job timeout
        (3000, 4000, 3000),  # an explicit larger timeout wins over the cap
    ],
)
def test_ready_deadline_seconds(timeout: int, expected: int, want: int):
    assert dfl.ready_deadline_seconds(timeout, expected) == want


def test_wake_waits_for_a_slow_source_past_the_default_timeout(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    # DATFORG-325: a ThoughtSpot cluster takes ~12 min; the default 600s would
    # fail the wake while the cluster is still starting. The clock advances 60s
    # per poll, so 12 polls of RESUMING = 720s > 600s.
    _stub_holder_create(http)
    df["statuses"] = ["PAUSED"] + ["RESUMING"] * 12 + ["PROVISIONED"]
    df["expected_wake"] = 900
    clock = {"t": 0.0}
    monkeypatch.setattr(dfl.time, "monotonic", lambda: clock["t"])

    def _sleep(seconds):
        clock["t"] += seconds

    assert (
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=60,
            sleep=_sleep,
        )
        == Outcome.READY
    )
    assert df["resumed"] == 1


def test_wake_still_times_out_at_the_widened_deadline(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    _stub_holder_create(http)
    df["statuses"] = ["RESUMING"]
    df["expected_wake"] = 900
    clock = {"t": 0.0}
    monkeypatch.setattr(dfl.time, "monotonic", lambda: clock["t"])

    def _sleep(seconds):
        clock["t"] += seconds

    with pytest.raises(DataforgeLifecycleError, match="within 1200s"):
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=60,
            sleep=_sleep,
        )


def test_wake_times_out_named_within_the_job_budget_after_slow_setup(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    # lens F-a0a99c: setup (checkout + VPN) took 8 of the job's 30 min, and the
    # source expects a 20-min wake. The 25-min cap would outlive the job; the
    # wait must instead stop at what is left (22 min less the exit reserve), so
    # the script raises its named error before the runner kills the job.
    _stub_holder_create(http)
    df["statuses"] = ["RESUMING"]
    df["expected_wake"] = 1200
    clock = {"t": 0.0}
    monkeypatch.setattr(dfl.time, "monotonic", lambda: clock["t"])

    def _sleep(seconds):
        clock["t"] += seconds

    job_started = 1_000_000.0
    deadline = job_started + 30 * 60
    after_setup = job_started + 8 * 60
    budget = 22 * 60 - dfl.JOB_EXIT_RESERVE_SECONDS
    with pytest.raises(
        DataforgeLifecycleError, match=rf"within {budget}s — all the wake job had left"
    ):
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=60,
            job_deadline_epoch=deadline,
            sleep=_sleep,
            wall_clock=lambda: after_setup,
        )
    assert clock["t"] <= budget  # never waited past the job's remaining time


def test_wake_job_budget_does_not_shorten_a_wait_that_fits(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    _stub_holder_create(http)
    df["statuses"] = ["RESUMING"]
    df["expected_wake"] = 900
    clock = {"t": 0.0}
    monkeypatch.setattr(dfl.time, "monotonic", lambda: clock["t"])

    def _sleep(seconds):
        clock["t"] += seconds

    with pytest.raises(DataforgeLifecycleError, match=r"within 1200s \(last"):
        wake(
            BASE,
            RID,
            REPO,
            1,
            1,
            ready_timeout_seconds=600,
            poll_seconds=60,
            job_deadline_epoch=1_000_000.0 + 30 * 60,
            sleep=_sleep,
            wall_clock=lambda: 1_000_000.0 + 60,
        )


def test_wake_job_deadline_matches_the_workflow_timeout():
    # The workflow records WAKE_JOB_DEADLINE as start + N min; N must be the
    # wake job's timeout-minutes, or the bound protects against the wrong limit.
    workflow = (_SCRIPTS_DIR.parent / "workflows" / "tests-reusable.yaml").read_text()
    job = yaml.safe_load(workflow)["jobs"]["wake-dataforge-source"]
    record = next(
        s["run"]
        for s in job["steps"]
        if s.get("name") == "Record the wake job's deadline"
    )
    assert f"+ {job['timeout-minutes']} * 60" in record
    assert job["steps"][0]["name"] == "Record the wake job's deadline"


def test_main_reads_job_deadline_from_env(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, object] = {}
    monkeypatch.setenv("WAKE_JOB_DEADLINE", "1234.5")
    monkeypatch.setattr(dfl, "wake", lambda *a, **k: seen.update(k))
    assert (
        dfl.main(
            ["--mode", "wake", "--resource-id", RID, "--repo", REPO, "--run-id", "1"]
        )
        == 0
    )
    assert seen["job_deadline_epoch"] == 1234.5


def test_read_resource_parses_expected_wake(monkeypatch: pytest.MonkeyPatch):
    docs = iter(
        [
            {"status": "PAUSED", "expected_wake_seconds": 900},
            {"status": "PROVISIONED"},
            {"status": "PAUSED", "expected_wake_seconds": "900"},
            {"status": "PAUSED", "expected_wake_seconds": True},
        ]
    )
    monkeypatch.setattr(dfl, "_df_request", lambda *a, **k: next(docs))
    assert dfl.read_resource(BASE, "t", RID) == dfl.ResourceState("PAUSED", 900)
    assert dfl.read_resource(BASE, "t", RID) == dfl.ResourceState("PROVISIONED", 0)
    assert dfl.read_resource(BASE, "t", RID).expected_wake_seconds == 0
    assert dfl.read_resource(BASE, "t", RID).expected_wake_seconds == 0


# --- transient failures (a dropped connection must not fail the job) -------


class _Body:
    """Minimal urlopen context manager returning fixed bytes."""

    def __init__(self, raw: bytes):
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._raw


def _urlopen_playing(monkeypatch: pytest.MonkeyPatch, outcomes: list) -> list[str]:
    """Stub urlopen to play *outcomes* (bytes or exceptions) in order, repeating
    the last one; returns the list the requested methods are recorded in."""
    methods: list[str] = []

    def fake_urlopen(req: urllib.request.Request, timeout: int = 0):
        methods.append(req.get_method())
        outcome = outcomes[min(len(methods), len(outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return _Body(outcome)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return methods


def test_state_read_survives_a_dropped_connection(monkeypatch: pytest.MonkeyPatch):
    """The 2026-12-09 failure: one poll read timed out at the ingress while the
    API was healthy, and the wake job failed on it. The next attempt answers."""
    methods = _urlopen_playing(
        monkeypatch,
        [urllib.error.URLError("timed out"), b'{"status": "RESUMING"}'],
    )
    assert dfl.read_resource(BASE, "t", RID).status == "RESUMING"
    assert methods == ["GET", "GET"]


@pytest.mark.parametrize("call", [dfl.resume_resource, dfl.pause_resource])
def test_resume_and_pause_retry_a_transient_failure(
    monkeypatch: pytest.MonkeyPatch, call
):
    """DataForge's pause and resume are idempotent, so the POST is retried too."""
    methods = _urlopen_playing(
        monkeypatch, [ConnectionResetError("reset by peer"), b"{}"]
    )
    call(BASE, "t", RID)
    assert methods == ["POST", "POST"]


@pytest.mark.parametrize(
    ("failure", "named"),
    [
        (urllib.error.URLError("timed out"), "URLError — is the VPN up"),
        (IncompleteRead(b""), "IncompleteRead — is the VPN up"),
        (urllib.error.HTTPError(BASE, 503, "unavailable", Message(), None), "HTTP 503"),
    ],
    ids=["no-connection", "cut-mid-response", "gateway-503"],
)
def test_api_that_stays_unreachable_fails_named_as_unreachable(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, named: str
):
    """No answer from the API itself, for the whole retry window: a named error
    (never a traceback) of the kind the wake's poll waits out."""
    methods = _urlopen_playing(monkeypatch, [failure])
    with pytest.raises(DataforgeUnreachableError, match=named):
        dfl.read_resource(BASE, "t", RID)
    assert len(methods) > 3


def test_a_real_answer_from_the_api_is_not_retried(monkeypatch: pytest.MonkeyPatch):
    """A 4xx is DataForge's answer (not paused, forbidden, unknown id): retrying
    it would only delay the named error, and the wake must not wait it out."""
    rejection = urllib.error.HTTPError(BASE, 409, "conflict", Message(), None)
    methods = _urlopen_playing(monkeypatch, [rejection])
    with pytest.raises(DataforgeLifecycleError, match="HTTP 409") as caught:
        dfl.resume_resource(BASE, "t", RID)
    assert methods == ["POST"]
    assert not isinstance(caught.value, DataforgeUnreachableError)


def test_poll_read_is_not_retried_past_the_readiness_deadline(
    monkeypatch: pytest.MonkeyPatch,
):
    """A retry that cannot finish inside the wait would run the wake into the
    runner's kill instead of its own named error."""
    methods = _urlopen_playing(monkeypatch, [urllib.error.URLError("timed out")])
    with pytest.raises(DataforgeLifecycleError, match="URLError"):
        dfl.read_resource(BASE, "t", RID, retry_until=time.monotonic() + 10)
    assert methods == ["GET"]


def test_wake_bounds_poll_retries_by_its_own_deadline(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    _stub_holder_create(http)
    seen: list[float | None] = []

    def _read(base, token, rid, *, retry_until=None):
        seen.append(retry_until)
        return dfl.ResourceState("PROVISIONED")

    monkeypatch.setattr(dfl, "read_resource", _read)
    before = time.monotonic()
    wake(BASE, RID, REPO, 7, 1, ready_timeout_seconds=600, poll_seconds=15)
    assert len(seen) == 1 and seen[0] is not None
    assert before + 600 <= seen[0] <= time.monotonic() + 600


def test_wake_bounds_every_dataforge_retry_by_the_job_deadline(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    """No call in a wake may retry into the runner's kill. The token exchange,
    which runs before the wait, stops at the job deadline less the reserve; the
    state read, the resume and the read after a failed resume stop at the wait's
    own deadline, which is never later."""
    _stub_holder_create(http)
    token_bounds: list[float | None] = []
    wait_bounds: list[float | None] = []
    statuses = iter(["PAUSED", "PROVISIONED"])

    def _token(base: str, *, retry_until: float | None = None) -> str:
        token_bounds.append(retry_until)
        return "svc"

    def _read(
        base: str, token: str, rid: str, *, retry_until: float | None = None
    ) -> dfl.ResourceState:
        wait_bounds.append(retry_until)
        return dfl.ResourceState(next(statuses))

    def _resume(
        base: str, token: str, rid: str, *, retry_until: float | None = None
    ) -> None:
        wait_bounds.append(retry_until)
        raise DataforgeLifecycleError("dataforge POST .../resume failed: URLError")

    def _status(
        base: str, token: str, rid: str, *, retry_until: float | None = None
    ) -> str:
        wait_bounds.append(retry_until)
        return "RESUMING"

    monkeypatch.setattr(dfl, "service_token", _token)
    monkeypatch.setattr(dfl, "read_resource", _read)
    monkeypatch.setattr(dfl, "resume_resource", _resume)
    monkeypatch.setattr(dfl, "resource_status", _status)
    # A frozen monotonic clock makes every bound wake derives an exact value:
    # 300s to the job deadline, less the reserve. The wait's own deadline is
    # min(ready timeout, job budget) past the same instant, so it lands on the
    # job bound here and would land past it if the job budget were dropped.
    now = 5_000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)

    job_bound = now + 300 - dfl.JOB_EXIT_RESERVE_SECONDS
    wake(
        BASE,
        RID,
        REPO,
        7,
        1,
        ready_timeout_seconds=600,
        poll_seconds=15,
        job_deadline_epoch=1_300.0,
        wall_clock=lambda: 1_000.0,
        sleep=lambda _: None,
    )
    assert token_bounds == [job_bound]
    # read (PAUSED), resume, read after the failed resume, read (PROVISIONED)
    assert wait_bounds == [job_bound] * 4


# --- an unreachable DataForge during the wait means "not ready yet" ---------

_UNREACHABLE = DataforgeUnreachableError(
    "dataforge GET .../resources/x failed: URLError — is the VPN up?"
)


def _wake_on_the_test_clock() -> Outcome:
    """A 600s wake polled every 15s. ``sleep`` is passed at call time: wake's
    default was bound at import, before the suite's clock-advancing sleep."""
    return wake(
        BASE,
        RID,
        REPO,
        7,
        1,
        ready_timeout_seconds=600,
        poll_seconds=15,
        sleep=time.sleep,
    )


def _reads_playing(
    monkeypatch: pytest.MonkeyPatch, outcomes: list[str | Exception]
) -> list[int]:
    """Stub the state read to play *outcomes* (a status or an exception) in
    order, repeating the last one; returns the list each read is counted in."""
    reads: list[int] = []

    def _read(
        base: str, token: str, rid: str, *, retry_until: float | None = None
    ) -> dfl.ResourceState:
        reads.append(1)
        outcome = outcomes[min(len(reads), len(outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return dfl.ResourceState(outcome)

    monkeypatch.setattr(dfl, "read_resource", _read)
    return reads


def test_wake_polls_through_reads_that_cannot_reach_dataforge(
    http: FakeHTTP,
    df,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """The 2026-12-09 failure, in full: the ingress dropped calls for minutes of
    a wait that is itself minutes long. A read that cannot reach DataForge is a
    poll that learned nothing, not a failed wake."""
    _stub_holder_create(http)
    reads = _reads_playing(
        monkeypatch,
        [_UNREACHABLE, "RESUMING", _UNREACHABLE, _UNREACHABLE, "PROVISIONED"],
    )
    outcome = _wake_on_the_test_clock()
    assert outcome == Outcome.READY
    assert len(reads) == 5
    out = capsys.readouterr().out
    assert out.count("dataforge is unreachable; polling again") == 3
    assert "dataforge source is RESUMING; waiting (15s of up to 600s)." in out


def test_wake_issues_the_resume_again_when_the_first_never_arrived(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    _stub_holder_create(http)
    _reads_playing(monkeypatch, ["PAUSED", "PAUSED", "RESUMING", "PROVISIONED"])
    resumes: list[int] = []

    def _resume(
        base: str, token: str, rid: str, *, retry_until: float | None = None
    ) -> None:
        resumes.append(1)
        if len(resumes) == 1:
            raise _UNREACHABLE

    monkeypatch.setattr(dfl, "resume_resource", _resume)
    df["statuses"] = ["PAUSED"]  # the read after the failed resume
    outcome = _wake_on_the_test_clock()
    assert outcome == Outcome.READY
    assert len(resumes) == 2


def test_wake_names_an_unreachable_dataforge_at_the_readiness_deadline(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    """Unreachable for the whole wait: the error says so and carries the last
    failure, where "it may be stuck" would blame the source."""
    _stub_holder_create(http)
    reads = _reads_playing(monkeypatch, [_UNREACHABLE])
    with pytest.raises(DataforgeLifecycleError) as caught:
        _wake_on_the_test_clock()
    message = str(caught.value)
    assert "unreachable when the wait for the pinned resource ended" in message
    assert "after 600s (last status never read)" in message
    assert "URLError — is the VPN up?" in message
    assert len(reads) == 41  # one per 15s poll across the 600s wait


def test_wake_fails_at_once_when_dataforge_rejects_the_state_read(
    http: FakeHTTP, df, monkeypatch: pytest.MonkeyPatch
):
    _stub_holder_create(http)
    forbidden = DataforgeLifecycleError(
        "dataforge GET .../resources/x failed: HTTP 403 (forbidden)"
    )
    reads = _reads_playing(monkeypatch, [forbidden])
    with pytest.raises(DataforgeLifecycleError, match="HTTP 403"):
        _wake_on_the_test_clock()
    assert len(reads) == 1


# --- main ------------------------------------------------------------------


def test_main_noop_success_without_pin(capsys):
    assert (
        dfl.main(
            ["--mode", "wake", "--resource-id", "", "--repo", REPO, "--run-id", "1"]
        )
        == 0
    )
    assert "nothing to wake" in capsys.readouterr().out


def test_main_requires_repo_and_run_id():
    assert (
        dfl.main(
            ["--mode", "wake", "--resource-id", RID, "--repo", "", "--run-id", "0"]
        )
        == 1
    )
