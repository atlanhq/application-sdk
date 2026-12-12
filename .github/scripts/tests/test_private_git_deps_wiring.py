"""Wiring of the private-git-dependency token in the CI reusables (FND-4740).

An app that pins a PRIVATE atlanhq git dependency needs a GitHub token for the
``uv sync`` / ``uv lock`` that clones it. These jobs used to write that token
(the org-admin ORG_PAT_GITHUB) into ``~/.gitconfig`` and expose it as job-level
env, so every later step, including the tests, pre-commit hooks and
conformance series that import app code, could read it.

They now mint a read-only fleet App token scoped to the app's private repos
(``.github/actions/scoped-private-deps-token``, pinned by ``_scoped_mint.py``)
and hand it to
``.github/scripts/git_auth.py`` alone, which uses it only to mirror-clone those
repos: uv, and every build backend it runs, install from the local mirrors
with no token in their env (lens round 5). These tests pin that shape, so a
later edit cannot quietly put the token back in reach of app code:

* no step writes git config, and no job exposes a token as job-level env;
* the token is minted read-only, from the App, scoped to the repos the app
  names, never unscoped and never from ORG_PAT_GITHUB;
* it is read only by the guard and by steps that run it through git_auth.py
  (directly, or via a composite's ``git-auth-token`` input), and inside the
  composites only by git_auth.py steps;
* a missing token fails with an error naming the secrets.

The protected behaviour (what a child process can see) is GitHub Actions' and
git's own; git_auth.py itself is executed in test_git_auth.py.
"""

from __future__ import annotations

import copy
import re
from typing import Any

import pytest
from _scoped_mint import (
    NOT_REQUIRED,
    PREPARE_ID,
    assert_action_shape,
    assert_inline_scoped_mint,
    assert_prepare_app_job_mint,
    assert_prepared_mint,
    assert_scoped_mint,
    calls,
    load_action,
)
from _workflows import (
    ACTIONS,
    PREPARE_APP_JOB,
    WORKFLOWS,
    job,
    load_workflow,
    steps,
    triggers,
)
from _workflows import load_action as load_composite

Step = dict[str, Any]

#: (workflow file, job id, the boolean input that opts a caller in). Each
#: mints on that input; e2e mints on every run (the image build needs it too)
#: and requires the token only with the input (``E2E_UNGATED``).
JOBS = [
    # tests-reusable.yaml's tiers, in the workflows it calls (FND-4676).
    ("unit-tests-reusable.yaml", "unit", "private-git-deps"),
    ("integration-tests-reusable.yaml", "integration", "private-git-deps"),
    ("e2e-tests-reusable.yaml", "e2e", "private-git-deps"),
    ("unit-tests-reusable.yaml", "api-member", "private-git-deps"),
    ("checks-reusable.yaml", "pre-commit", "private-git-deps"),
    ("conformance-reusable.yaml", "suite", "private-git-deps"),
    ("release-version-bump.yaml", "bump-version", "private_git_auth"),
]
JOB_IDS = [f"{wf}:{job}" for wf, job, _ in JOBS]
E2E_UNGATED = {("e2e-tests-reusable.yaml", "e2e")}
#: Still inline: the SDK's own PRs run it (sdk-gate.yaml, conformance.yaml), so
#: it cannot call an action that is not on main yet. Moves to the action in a
#: follow-up once this one has merged.
INLINE = {("conformance-reusable.yaml", "suite")}
#: Mint through the prepare-app-job composite (FND-6176), so the token is its
#: ``token`` output.
PREPARED = {
    ("unit-tests-reusable.yaml", "unit"),
    ("integration-tests-reusable.yaml", "integration"),
    ("unit-tests-reusable.yaml", "api-member"),
}

#: Composites that receive the token as ``git-auth-token``.
COMPOSITES = [
    "setup-deps",
    "connector-unit-tests",
    "connector-integration-tests",
    "sdr-e2e",
]

MINT_ID = "git-deps-token"
TOKEN_REF = f"steps.{MINT_ID}.outputs.token"
PREPARED_TOKEN_REF = f"steps.{PREPARE_ID}.outputs.token"


def _token_ref(workflow_file: str, job_id: str) -> str:
    if (workflow_file, job_id) in PREPARED:
        return PREPARED_TOKEN_REF
    return TOKEN_REF


REPOS_ID = "git-deps-repos"
REPOS_REF = f"steps.{REPOS_ID}.outputs.repositories"
#: ``python3 <path>/git_auth.py run -- <cmd>``; the path may be quoted and hold
#: an expression (``"${{ github.action_path }}/../../scripts/git_auth.py"``).
GIT_AUTH_RUN = re.compile(r'python3 "?[^\n"]*/git_auth\.py"? run -- \S')
#: ``python3 <path>/git_auth.py mirror``: the only kind of step that may hold the
#: token. It exits before uv runs, so no ancestor of a build backend has it.
GIT_AUTH_MIRROR = re.compile(r'python3 "?[^\n"]*/git_auth\.py"? mirror\s*$')
GIT_CONFIG_WRITE = re.compile(
    r"git config\b.*(insteadOf|--global|extraheader)|insteadOf"
)


def _with(step: Step) -> dict[str, Any]:
    value = step.get("with")
    return value if isinstance(value, dict) else {}


def _runs_git_auth(step: Step) -> bool:
    return bool(GIT_AUTH_RUN.search(step.get("run", "")))


def _mirrors(step: Step) -> bool:
    return bool(GIT_AUTH_MIRROR.search(step.get("run", "")))


# ── No persisted credential, no job-wide token ────────────────────────────────


@pytest.mark.parametrize(("workflow_file", "job_id", "flag"), JOBS, ids=JOB_IDS)
def test_no_step_writes_a_git_credential(
    workflow_file: str, job_id: str, flag: str
) -> None:
    writers = [
        s.get("name")
        for s in steps(job(load_workflow(workflow_file), job_id))
        if GIT_CONFIG_WRITE.search(s.get("run", ""))
    ]
    assert writers == [], (
        "git config is readable by every later step, including app code"
    )


@pytest.mark.parametrize(("workflow_file", "job_id", "flag"), JOBS, ids=JOB_IDS)
def test_no_job_level_token(workflow_file: str, job_id: str, flag: str) -> None:
    env = job(load_workflow(workflow_file), job_id).get("env") or {}
    assert "GIT_TOKEN" not in env
    leaked = [
        k
        for k, v in env.items()
        if "ORG_PAT_GITHUB" in str(v) or _token_ref(workflow_file, job_id) in str(v)
    ]
    assert leaked == [], "job-level env reaches every step"


# ── The mint ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("workflow_file", "job_id", "flag"), JOBS, ids=JOB_IDS)
def test_token_is_minted_scoped_to_the_apps_private_repos(
    workflow_file: str, job_id: str, flag: str
) -> None:
    job_steps = steps(job(load_workflow(workflow_file), job_id))
    if (workflow_file, job_id) in INLINE:
        # Includes the fail-closed guard straight after the soft mint.
        assert_inline_scoped_mint(
            job_steps, mint_id=MINT_ID, repos_id=REPOS_ID, cond=f"inputs.{flag}"
        )
    elif (workflow_file, job_id) in PREPARED:
        assert_prepared_mint(job_steps, flag=flag)
    elif (workflow_file, job_id) in E2E_UNGATED:
        assert_scoped_mint(
            job_steps, mint_id=MINT_ID, cond=None, require=f"${{{{ inputs.{flag} }}}}"
        )
    else:
        # `require` omitted: the action's default, so a failed mint fails here.
        assert_scoped_mint(job_steps, mint_id=MINT_ID, cond=f"inputs.{flag}")


def test_the_action_fails_closed() -> None:
    assert_action_shape(load_action())


def test_prepare_app_job_mints_through_the_action() -> None:
    assert_prepare_app_job_mint(load_composite(PREPARE_APP_JOB))


def _workflow_calls() -> list[tuple[tuple[str, str, str], Step]]:
    found: list[tuple[tuple[str, str, str], Step]] = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        jobs: dict[str, dict[str, Any]] = load_workflow(path).get("jobs") or {}
        for job_id, body in jobs.items():
            for step in calls(body.get("steps") or []):
                found.append(((path.name, job_id, str(step.get("id"))), step))
    return found


def test_every_call_requires_the_token_or_says_why_not() -> None:
    """``require: "false"`` only where an empty token fails visibly later on."""
    found = _workflow_calls()
    # Plus prepare-app-job's own call, which leaves `require` at its default
    # (test_prepare_app_job_mints_through_the_action).
    assert len(found) == 8
    opted_out = {site for site, step in found if _with(step).get("require") == "false"}
    assert opted_out == set(NOT_REQUIRED)
    for site, step in found:
        require = _with(step).get("require")
        assert require in (None, "false", "${{ inputs.private-git-deps }}"), site


def test_no_inline_mint_outside_the_action() -> None:
    """``git_auth.py repos`` runs in the action, and inline only in ``INLINE``."""
    inline: set[tuple[str, str]] = set()
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        jobs: dict[str, dict[str, Any]] = load_workflow(path).get("jobs") or {}
        for job_id, body in jobs.items():
            # A reusable-workflow call (`uses:`) has no steps; the sweep skips it.
            job_steps: list[Step] = body.get("steps") or []
            if any("git_auth.py repos" in s.get("run", "") for s in job_steps):
                inline.add((path.name, job_id))
    assert inline == INLINE


def test_inline_mint_without_its_guard_is_caught() -> None:
    """Red-green: dropping the guard after the inline soft mint fails the pin."""
    suite = steps(job(load_workflow("conformance-reusable.yaml"), "suite"))
    at = [s.get("id") for s in suite].index(MINT_ID)
    unguarded = suite[: at + 1] + suite[at + 2 :]
    with pytest.raises(AssertionError, match="fail-closed guard"):
        assert_inline_scoped_mint(
            unguarded,
            mint_id=MINT_ID,
            repos_id=REPOS_ID,
            cond="inputs.private-git-deps",
        )


def test_action_without_its_guard_is_caught() -> None:
    """Red-green: an action whose guard is gone, or fails open, fails the pin."""
    spec = load_action()
    spec["runs"]["steps"] = spec["runs"]["steps"][:2]
    with pytest.raises((AssertionError, ValueError)):
        assert_action_shape(spec)
    spec = load_action()
    guard = spec["runs"]["steps"][2]
    guard["if"] = guard["if"].replace(
        "inputs.require != 'false'", "inputs.require == 'true'"
    )
    with pytest.raises(AssertionError):
        assert_action_shape(spec)
    # Mentions `exit 1` and the secrets, but exits 0 (lens F-23fb19).
    spec = load_action()
    spec["runs"]["steps"][2]["run"] = (
        'echo "::error::exit 1: pass FLEET_APP_ID and FLEET_APP_PRIVATE_KEY"\n'
    )
    with pytest.raises(AssertionError, match="exits 0"):
        assert_action_shape(spec)


def test_inline_guard_that_succeeds_is_caught() -> None:
    """Red-green: an inline guard that echoes but exits 0 fails the pin."""
    suite = copy.deepcopy(
        steps(job(load_workflow("conformance-reusable.yaml"), "suite"))
    )
    at = [s.get("id") for s in suite].index(MINT_ID)
    suite[at + 1]["run"] = suite[at + 1]["run"].replace("exit 1", "echo exit 1")
    with pytest.raises(AssertionError, match="exits 0"):
        assert_inline_scoped_mint(
            suite, mint_id=MINT_ID, repos_id=REPOS_ID, cond="inputs.private-git-deps"
        )


# ── Who reads the token ───────────────────────────────────────────────────────


def _readers(steps: list[Step], token_ref: str = TOKEN_REF) -> list[tuple[Step, str]]:
    """(step, where) for every place a step reads the minted token."""
    found: list[tuple[Step, str]] = []
    for step in steps:
        for key, value in (step.get("env") or {}).items():
            if token_ref in str(value):
                found.append((step, f"env.{key}"))
        for key, value in (step.get("with") or {}).items():
            if token_ref in str(value):
                found.append((step, f"with.{key}"))
        if token_ref in step.get("run", ""):
            found.append((step, "run"))
    return found


@pytest.mark.parametrize(("workflow_file", "job_id", "flag"), JOBS, ids=JOB_IDS)
def test_token_reaches_only_git_auth(
    workflow_file: str, job_id: str, flag: str
) -> None:
    readers = _readers(
        steps(job(load_workflow(workflow_file), job_id)),
        _token_ref(workflow_file, job_id),
    )
    assert readers, "the minted token is never used"
    for step, where in readers:
        name = step.get("name") or step.get("uses")
        if where == "env.GIT_TOKEN":
            assert _mirrors(step), (
                f"{name}: GIT_TOKEN on a step other than `git_auth.py mirror`"
            )
        elif where == "with.git-token" and "/actions/sdr-e2e@" in step["uses"]:
            # The image build's BuildKit secret (test_image_build_git_token.py).
            continue
        elif where == "with.git-auth-token":
            assert step["uses"].startswith(
                "atlanhq/application-sdk/.github/actions/"
            ), name
            assert step["uses"].split("/")[4].split("@")[0] in COMPOSITES, name
        else:
            pytest.fail(f"{name}: token read as {where}")


@pytest.mark.parametrize(("workflow_file", "job_id", "flag"), JOBS, ids=JOB_IDS)
def test_git_auth_steps_require_the_token_only_when_opted_in(
    workflow_file: str, job_id: str, flag: str
) -> None:
    for step, where in _readers(
        steps(job(load_workflow(workflow_file), job_id)),
        _token_ref(workflow_file, job_id),
    ):
        if where != "env.GIT_TOKEN":
            continue
        required = str(step["env"]["PRIVATE_GIT_DEPS"])
        assert required in {"true", f"${{{{ inputs.{flag} }}}}"}, step.get("name")
        if required == "true":
            assert f"inputs.{flag}" in step["if"], step.get("name")


@pytest.mark.parametrize(
    ("workflow_file", "job_id", "flag"),
    [j for j in JOBS if j[0] != "release-version-bump.yaml"],
    ids=[i for i in JOB_IDS if not i.startswith("release")],
)
def test_composite_gets_the_token_only_when_opted_in(
    workflow_file: str, job_id: str, flag: str
) -> None:
    for step, where in _readers(
        steps(job(load_workflow(workflow_file), job_id)),
        _token_ref(workflow_file, job_id),
    ):
        if where == "with.git-auth-token":
            assert (
                step["with"]["git-auth-token"]
                == f"${{{{ inputs.{flag} && {_token_ref(workflow_file, job_id)} || '' }}}}"
            )


# ── Inside the composites ─────────────────────────────────────────────────────


@pytest.mark.parametrize("action", COMPOSITES)
def test_composite_hands_the_token_only_to_git_auth(action: str) -> None:
    spec = load_workflow(ACTIONS / action / "action.yaml")
    assert spec["inputs"]["git-auth-token"]["default"] == ""
    readers = 0
    for step in steps(spec):
        assert not GIT_CONFIG_WRITE.search(step.get("run", "")), step.get("name")
        env = step.get("env") or {}
        with_ = step.get("with") or {}
        if "inputs.git-auth-token" in str(env):
            assert list(
                k for k, v in env.items() if "inputs.git-auth-token" in str(v)
            ) == ["GIT_TOKEN"]
            assert _mirrors(step), step.get("name")
            readers += 1
        if "inputs.git-auth-token" in str(with_):
            assert step["uses"].startswith(
                "atlanhq/application-sdk/.github/actions/setup-deps@"
            )
            readers += 1
        assert "inputs.git-auth-token" not in step.get("run", ""), step.get("name")
    assert readers, f"{action} never uses git-auth-token"


def test_setup_deps_tokenless_install_is_unchanged() -> None:
    """A caller without a token installs exactly as before (and never needs python3)."""
    by_name = {
        s.get("name"): s
        for s in steps(load_workflow(ACTIONS / "setup-deps" / "action.yaml"))
    }
    plain = by_name["Install dependencies"]
    authed = by_name["Install dependencies (private git dependencies)"]
    assert (
        plain["if"]
        == "steps.cache-venv.outputs.cache-hit != 'true' && inputs.git-auth-token == ''"
    )
    assert "git_auth.py" not in plain["run"]
    assert (
        authed["if"]
        == "steps.cache-venv.outputs.cache-hit != 'true' && inputs.git-auth-token != ''"
    )
    assert "uv sync --all-extras --all-groups" in authed["run"]


# ── Release bump: callers pinned to an older sdk_scripts_ref ─────────────────


def test_release_bump_relocks_without_git_auth_when_not_opted_in() -> None:
    """A caller pinning ``sdk_scripts_ref`` to a revision without git_auth.py
    must still bump: the no-private-deps path never runs it."""
    relocks = [
        s
        for s in steps(job(load_workflow("release-version-bump.yaml"), "bump-version"))
        if "uv lock" in s.get("run", "")
    ]
    assert [s["if"] for s in relocks] == [
        "${{ !inputs.private_git_auth }}",
        "inputs.private_git_auth",
    ]
    plain, authed = relocks
    assert plain["run"].strip() == "uv lock"
    assert "env" not in plain
    assert _runs_git_auth(authed)


# ── The token never shares a step with uv (lens round 6) ─────────────────────


def _all_steps() -> list[tuple[str, Step]]:
    found: list[tuple[str, Step]] = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        jobs: dict[str, dict[str, Any]] = load_workflow(path).get("jobs") or {}
        for job_id, body in jobs.items():
            # A reusable-workflow call (`uses:`) has no steps; the sweep skips it.
            for step in body.get("steps") or []:
                found.append((f"{path.name}:{job_id}", step))
    for path in sorted(ACTIONS.glob("*/action.y*ml")):
        runs: dict[str, Any] = load_workflow(path).get("runs") or {}
        for step in runs.get("steps") or []:
            found.append((path.parent.name, step))
    return found


def test_no_step_that_runs_uv_through_git_auth_holds_a_token() -> None:
    """A build backend can read /proc/<pid>/environ of every ancestor, so the
    step that starts uv (``git_auth.py run``, certify's ``install-deps``) must
    have no token in its env; ``git_auth.py run`` refuses one too."""
    offenders = [
        f"{where}: {step.get('name')}"
        for where, step in _all_steps()
        if (_runs_git_auth(step) or "certify.py install-deps" in step.get("run", ""))
        and (
            "GIT_TOKEN" in (step.get("env") or {})
            or "token" in str(step.get("env") or {}).lower()
        )
    ]
    assert offenders == []


def test_every_token_holding_step_only_mirrors() -> None:
    """Wherever GIT_TOKEN is set, the step runs ``git_auth.py mirror`` and
    nothing else, or is an image build handing it to BuildKit."""
    for where, step in _all_steps():
        if "GIT_TOKEN" not in (step.get("env") or {}):
            continue
        run = step.get("run", "")
        if "--secret" in run or "build-app-image" in where:
            continue  # BuildKit secret (test_image_build_git_token.py)
        assert _mirrors(step), f"{where}: {step.get('name')}"
        assert run.strip().count("\n") == 0, f"{where}: mirror step does more"


# ── Conformance: the vendored detect action never sees the token ─────────────


def test_conformance_presyncs_before_the_dependency_series() -> None:
    suite = steps(job(load_workflow("conformance-reusable.yaml"), "suite"))
    ids = [s.get("id") for s in suite]
    presync = ids.index("git-deps-presync")
    detect = ids.index("detect-dependency")
    assert presync < detect
    # Same plain sync the vendored action runs, so its own sync fetches nothing.
    assert suite[presync]["run"].endswith("run -- uv sync")
    # A failed pre-sync stops D rather than letting it fail again, unexplained.
    assert "steps.git-deps-presync.outcome != 'failure'" in suite[detect]["if"]
    assert "GIT_TOKEN" not in str(suite[detect].get("env") or {})
    assert "git-auth" not in str(suite[detect].get("with") or {})


# ── Interface: callers pin @main and must keep parsing ───────────────────────


@pytest.mark.parametrize(
    "workflow_file",
    [
        "tests-reusable.yaml",
        "checks-reusable.yaml",
        "conformance-reusable.yaml",
        "release-version-bump.yaml",
    ],
)
def test_secrets_interface_keeps_org_pat_and_declares_the_app(
    workflow_file: str,
) -> None:
    secrets = triggers(load_workflow(workflow_file))["workflow_call"]["secrets"]
    # Still declared: a caller that maps it explicitly would fail at startup.
    assert "ORG_PAT_GITHUB" in secrets
    for name in ("FLEET_APP_ID", "FLEET_APP_PRIVATE_KEY"):
        assert secrets[name]["required"] is False


# ── Hosted api member: the member's wheel install clones the private deps ────


def test_api_member_installs_through_git_auth_after_the_mirror() -> None:
    member = steps(job(load_workflow("unit-tests-reusable.yaml"), "api-member"))
    names = [s.get("name") for s in member]
    mirror = names.index("Mirror private git dependencies")
    install = names.index("Install the api member alone and mount it like the host")
    assert mirror < install
    assert _mirrors(member[mirror])
    assert "uv pip install" in member[install]["run"]
    assert re.search(
        r"git_auth\.py run -- \\\n\s*uv pip install", member[install]["run"]
    ), "the member's install must run through git_auth.py"


# ── Image build: the SDK repin's re-lock clones the private deps on the host ──


def test_build_image_relocks_through_git_auth_after_the_mirror() -> None:
    """With an SDK ref, build-app-image runs `uv lock` on the runner, which has
    no ssh key: a git+ssh pin failed with `Permission denied (publickey)`."""
    build = steps(load_workflow(ACTIONS / "build-app-image" / "action.yaml"))
    names = [s.get("name") for s in build]
    mirror = build[names.index("Mirror private git dependencies (pre-build)")]
    repin = build[names.index("Pin application-sdk to dispatched ref (pre-build)")]
    assert names.index(mirror["name"]) < names.index(repin["name"])
    assert _mirrors(mirror)
    assert mirror["env"]["GIT_TOKEN"] == "${{ inputs.git-token }}"
    assert mirror["if"] == "inputs.application-sdk-ref != '' && inputs.git-token != ''"
    assert re.search(r"git_auth\.py\" run -- uv lock$", repin["run"].strip())
    assert "GIT_TOKEN" not in (repin.get("env") or {})
    # The clone must not fetch LFS objects (a 30 MB jar failed the build).
    assert repin["env"]["GIT_LFS_SKIP_SMUDGE"] == "1"
