"""Every fleet App-token mint is scoped, or is a reviewed exemption (FND-4902,
FND-5240).

``actions/create-github-app-token`` grants, by default, every permission the
App holds; with ``owner`` set and no ``repositories``, it grants them on every
repository in the installation. A read-only reporter minted that way holds the
same all-permission, fleet-wide token as the Renovate runner, and nothing
stopped the next copy.

Two rules, each with its own exemption table:

* **Permissions.** Every mint sets at least one ``permission-*`` input, with
  no exemptions: :func:`test_mint_requests_permissions` fails an unscoped one.
  ``PERMISSIONS`` pins each mint's exact set, so widening or narrowing one
  shows up here as well as in the workflow. The mints that predated the guard
  were scoped in FND-5240.
* **Repositories.** A mint that sets ``owner`` sets ``repositories``.
  (``owner`` and ``repositories`` both unset scopes the token to the current
  repository, which is already narrow.) ``OWNER_WIDE`` lists the mints that
  need fleet reach, each with the reason a reviewer accepted.

``READ_ONLY_FLEET`` pins the permission sets of the owner-wide mints that only
read the fleet. An under-scoped token fails at the first API call, so each
set is exactly what the job's scripts call; the workflow comments name the
endpoint behind every permission.

Keys are ``(file, job, step id)``: step ids repeat across and within files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
GITHUB = REPO_ROOT / ".github"

FILES = sorted(
    [*GITHUB.glob("workflows/*.yml"), *GITHUB.glob("workflows/*.yaml")]
    + [*GITHUB.glob("actions/*/action.yml"), *GITHUB.glob("actions/*/action.yaml")]
)

APP_TOKEN_ACTION = "actions/create-github-app-token@"

Key = tuple[str, str, str]
Step = dict[str, Any]

#: Mints with ``owner`` and no ``repositories``: the token reaches every repo
#: in the installation. Each needs fleet reach it can only learn at run time.
OWNER_WIDE: dict[Key, str] = {
    ("actions-cost-report.yaml", "report", "app-token"): (
        "reads Actions runs on a sample of fleet repos discovered at run time"
    ),
    ("gate-enforcement-dashboard.yaml", "gate-enforcement", "app-token"): (
        "reads rulesets and PR check rollups on every fleet repo"
    ),
    ("update-fleet-dashboards.yaml", "fleet-dashboards", "app-token"): (
        "reads Actions artifacts on every fleet repo"
    ),
    ("prune-dashboard-repo.yaml", "prune", "app-token"): (
        "asks whether each stored dashboard repo is archived, and builds the "
        "fleet roster"
    ),
    ("renovate-dashboard.yaml", "renovate-dashboard", "app-token"): (
        "scans Renovate PRs fleet-wide and re-arms their auto-merge"
    ),
    ("renovate.yaml", "discover", "app-token"): (
        "discovers the repos self-hosted Renovate runs on"
    ),
    ("renovate.yaml", "renovate", "app-token"): (
        "self-hosted Renovate opens and updates PRs across the fleet"
    ),
    ("renovate-rebase-conflicted.yaml", "rebase", "app-token"): (
        "rebases conflicted Renovate PRs across the fleet"
    ),
    ("conformance-publish.yml", "fan-out", "app-token"): (
        "fans a conformance release out to every consumer repo"
    ),
    ("conformance-resync.yml", "resync", "app-token"): (
        "opens bootstrap resync PRs across the fleet"
    ),
    ("contract-toolkit-publish.yml", "fan-out", "app-token"): (
        "fans a contract-toolkit release out to every consumer repo"
    ),
    ("tag-and-publish.yaml", "fan-out", "app-token"): (
        "fans an SDK release out to every consumer repo"
    ),
}

#: Owner-wide mints that only read the fleet: their exact permissions.
#: Each value is ``read``; metadata read is always granted and not listed.
READ_ONLY_FLEET: dict[Key, frozenset[str]] = {
    ("actions-cost-report.yaml", "report", "app-token"): frozenset(
        {"actions", "checks", "contents"}
    ),
    ("gate-enforcement-dashboard.yaml", "gate-enforcement", "app-token"): frozenset(
        {"actions", "checks", "contents", "pull-requests", "statuses"}
    ),
    ("update-fleet-dashboards.yaml", "fleet-dashboards", "app-token"): frozenset(
        {"actions", "contents"}
    ),
    ("prune-dashboard-repo.yaml", "prune", "app-token"): frozenset({"contents"}),
    ("renovate.yaml", "discover", "app-token"): frozenset({"contents"}),
    ("renovate-rebase-conflicted.yaml", "rebase", "app-token"): frozenset(
        {"contents", "pull-requests"}
    ),
}


#: Every mint's exact ``permission-*`` set, so a permission added to or dropped
#: from a mint is a reviewed change here as well as in the workflow. Each set was
#: traced to the calls its job makes; the mint's comment names them (FND-5240).
#: Values are ``read`` or ``write``; metadata read is always granted.
PERMISSIONS: dict[Key, dict[str, str]] = {
    ("actions-cost-report.yaml", "report", "app-token"): {
        "actions": "read",
        "checks": "read",
        "contents": "read",
    },
    ("actions/scoped-private-deps-token/action.yaml", "runs", "git-deps-token"): {
        "contents": "read"
    },
    ("build-and-publish-app.yaml", "app-deployment-dispatcher", "app-token"): {
        "contents": "write"
    },
    ("build-and-publish-app.yaml", "certify", "app-token"): {"contents": "read"},
    ("build-and-publish-app.yaml", "leak-scan", "app-token"): {"contents": "read"},
    ("build-and-scan.yaml", "security-gate", "app-token"): {"contents": "read"},
    ("capability-manifest-regen.yaml", "commit", "app-token"): {"contents": "write"},
    ("capability-manifest-regen.yaml", "regen", "app-token"): {"contents": "read"},
    ("check-dapr-version.yaml", "sync", "fleet-token"): {
        "contents": "write",
        "issues": "write",
        "pull-requests": "write",
    },
    ("conformance-publish.yml", "fan-out", "app-token"): {
        "actions": "write",
        "contents": "read",
    },
    ("conformance-release.yml", "open-release-pr", "app-token"): {
        "contents": "write",
        "issues": "write",
        "pull-requests": "write",
    },
    ("conformance-resync.yml", "resync", "app-token"): {
        "contents": "write",
        "pull-requests": "write",
        "workflows": "write",
    },
    ("conformance-reusable.yaml", "suite", "git-deps-token"): {"contents": "read"},
    ("connector-reviewer-reusable.yaml", "review", "app"): {
        "actions": "read",
        "contents": "read",
        "issues": "write",
        "pull-requests": "write",
        "statuses": "write",
    },
    ("contract-toolkit-publish.yml", "fan-out", "app-token"): {
        "actions": "write",
        "contents": "read",
    },
    ("contract-toolkit-release.yml", "open-release-pr", "app-token"): {
        "contents": "write",
        "issues": "write",
        "pull-requests": "write",
    },
    ("e2e-callback-watchdog.yml", "sweep", "checks-app-token"): {
        "checks": "write",
        "pull-requests": "read",
    },
    ("e2e-tests-reusable.yaml", "build-host-image", "build-token"): {
        "contents": "read"
    },
    ("e2e-tests-reusable.yaml", "build-host-image", "host-token"): {"contents": "read"},
    ("e2e-tests-reusable.yaml", "lease-tenant", "host-lease-token"): {
        "contents": "write"
    },
    ("e2e-tests-reusable.yaml", "lease-tenant", "host-runs-token"): {"actions": "read"},
    ("e2e-tests-reusable.yaml", "prepare-host-image", "build-token"): {
        "contents": "read"
    },
    ("e2e-tests-reusable.yaml", "prepare-host-image", "host-token"): {
        "contents": "read"
    },
    ("e2e-tests-reusable.yaml", "prepare-tenant", "host-token"): {"contents": "read"},
    ("e2e-tests-reusable.yaml", "release-tenant", "host-lease-token"): {
        "contents": "write"
    },
    ("gate-enforcement-dashboard.yaml", "gate-enforcement", "app-token"): {
        "actions": "read",
        "checks": "read",
        "contents": "read",
        "pull-requests": "read",
        "statuses": "read",
    },
    ("harbor-release.yaml", "build", "app-token"): {"contents": "read"},
    ("lens.yml", "review", "app"): {
        "actions": "read",
        "contents": "read",
        "issues": "write",
        "pull-requests": "write",
        "statuses": "write",
    },
    ("prune-dashboard-repo.yaml", "prune", "app-token"): {"contents": "read"},
    ("pull_request.yaml", "build-sdk-base-image", "app-token"): {"contents": "read"},
    ("pull_request.yaml", "connector-tests", "app-token"): {"actions": "write"},
    ("pull_request.yaml", "connector-tests", "checks-app-token"): {"checks": "write"},
    ("pull_request.yaml", "sdr-k8s-e2e", "app-token"): {"actions": "write"},
    ("pull_request.yaml", "trivy-container", "app-token"): {"contents": "read"},
    ("release-version-bump.yaml", "bump-version", "app-token"): {
        "contents": "read",
        "issues": "write",
        "pull-requests": "write",
    },
    ("release-version-bump.yaml", "publish", "app-token"): {
        "contents": "write",
        "issues": "write",
        "pull-requests": "write",
    },
    ("release.yaml", "bump-version", "app-token"): {
        "contents": "read",
        "issues": "write",
        "pull-requests": "write",
    },
    ("renovate-branch-fixup.yaml", "publish", "app-token"): {"contents": "write"},
    ("renovate-dashboard.yaml", "renovate-dashboard", "app-token"): {
        "checks": "read",
        "contents": "write",
        "pull-requests": "write",
        "statuses": "read",
    },
    ("renovate-rebase-conflicted.yaml", "rebase", "app-token"): {
        "contents": "read",
        "pull-requests": "read",
    },
    ("renovate.yaml", "discover", "app-token"): {"contents": "read"},
    ("renovate.yaml", "renovate", "app-token"): {
        "administration": "read",
        "checks": "read",
        "contents": "write",
        "issues": "write",
        "members": "read",
        "pull-requests": "write",
        "statuses": "write",
        "vulnerability-alerts": "read",
    },
    ("review-approval-reconcile.yml", "reconcile", "app-token"): {
        "checks": "read",
        "contents": "read",
        "issues": "read",
        "pull-requests": "write",
        "statuses": "read",
    },
    ("sdk-tests-reusable.yaml", "unit", "app-token"): {
        "contents": "read",
        "pull-requests": "write",
    },
    ("stale.yml", "delete-stale-branches", "app-token"): {
        "contents": "write",
        "pull-requests": "read",
    },
    ("stale.yml", "stale", "app-token"): {
        "actions": "write",
        "issues": "write",
        "pull-requests": "write",
    },
    ("tag-and-publish.yaml", "fan-out", "app-token"): {
        "actions": "write",
        "contents": "read",
    },
    ("tag-and-publish.yaml", "release", "app-token"): {"contents": "write"},
    ("tag-and-release.yaml", "create-release", "app-token"): {"contents": "write"},
    # The `/gate-check` dispatch, and its `gate-check` request and verdict:
    # Release Gate trusts only the App's statuses (FND-5707).
    ("test-commands-reusable.yaml", "command", "app-token"): {
        "actions": "write",
        "statuses": "write",
    },
    ("test-commands-reusable.yaml", "gate-check-verdict", "app-token"): {
        "statuses": "write"
    },
    ("tests-reusable.yaml", "tests-passed", "repair-token"): {"actions": "write"},
    ("tests-reusable.yaml", "report-to-sdk", "app-token"): {
        "checks": "write",
        "contents": "read",
    },
    ("update-fleet-dashboards.yaml", "fleet-dashboards", "app-token"): {
        "actions": "read",
        "contents": "read",
    },
    ("vuln-reconcile-on-release.yml", "reconcile", "fleet-token"): {
        "contents": "write",
        "issues": "write",
        "pull-requests": "write",
    },
    ("vuln-triage.yml", "triage", "app"): {
        "contents": "write",
        "issues": "write",
        "pull-requests": "write",
    },
}


def _with(step: Step) -> dict[str, Any]:
    value = step.get("with")
    return value if isinstance(value, dict) else {}


def mints(name: str, doc: dict[str, Any]) -> dict[Key, Step]:
    """Every App-token mint in one workflow or composite action, by key."""
    jobs: dict[str, list[Step]]
    if "jobs" in doc:
        raw_jobs: dict[str, dict[str, Any] | None] = doc["jobs"] or {}
        jobs = {
            str(job_id): list((job or {}).get("steps") or [])
            for job_id, job in raw_jobs.items()
        }
    else:
        runs: dict[str, Any] = doc.get("runs") or {}
        jobs = {"runs": list(runs.get("steps") or [])}
    found: dict[Key, Step] = {}
    for job_id, steps in jobs.items():
        for step in steps:
            if not str(step.get("uses", "")).startswith(APP_TOKEN_ACTION):
                continue
            key = (name, job_id, str(step.get("id")))
            assert key not in found, f"two mints share the key {key}"
            found[key] = step
    return found


def permissions(step: Step) -> dict[str, str]:
    """``permission-*`` inputs, keyed by the permission name."""
    return {
        k.removeprefix("permission-"): str(v)
        for k, v in _with(step).items()
        if k.startswith("permission-")
    }


def is_owner_wide(step: Step) -> bool:
    """``owner`` set, ``repositories`` unset or empty: the whole installation."""
    w = _with(step)
    return bool(w.get("owner")) and not str(w.get("repositories") or "").strip()


def file_key(path: Path) -> str:
    """A workflow by its file name (they share one directory); a composite
    action by its path under ``.github``, since every one is ``action.yml``."""
    rel = path.relative_to(GITHUB)
    return rel.name if rel.parts[0] == "workflows" else rel.as_posix()


def _all_mints() -> dict[Key, Step]:
    found: dict[Key, Step] = {}
    for path in FILES:
        for key, step in mints(
            file_key(path), yaml.safe_load(path.read_text())
        ).items():
            assert key not in found, f"two mints share the key {key}"
            found[key] = step
    return found


ALL = _all_mints()


def test_mints_found() -> None:
    assert len(ALL) > 40


@pytest.mark.parametrize("key", sorted(ALL), ids=lambda k: ":".join(k))
def test_mint_requests_permissions(key: Key) -> None:
    assert permissions(ALL[key]), (
        f"{key}: the mint sets no permission-* input, so the token carries "
        "every permission the App holds. Request only what its consumers call "
        "(FND-4902, FND-5240)."
    )


@pytest.mark.parametrize("key", sorted(ALL), ids=lambda k: ":".join(k))
def test_mint_permissions_are_pinned(key: Key) -> None:
    assert key in PERMISSIONS, (
        f"{key}: add the mint's exact permission set to PERMISSIONS, after "
        "tracing it to the calls the job makes."
    )
    assert permissions(ALL[key]) == PERMISSIONS[key], (
        f"{key}: the mint requests {permissions(ALL[key])}, PERMISSIONS pins "
        f"{PERMISSIONS[key]}. Change both together, with the reason."
    )


def test_pinned_permissions_are_well_formed() -> None:
    stale = sorted(k for k in PERMISSIONS if k not in ALL)
    assert not stale, f"PERMISSIONS entries for mints that no longer exist: {stale}"
    for key, granted in PERMISSIONS.items():
        assert granted, f"{key}: an empty set grants every permission the App holds"
        assert set(granted.values()) <= {"read", "write"}, f"{key}: {granted}"
        assert "metadata" not in granted, f"{key}: metadata is always granted"


@pytest.mark.parametrize("key", sorted(ALL), ids=lambda k: ":".join(k))
def test_owner_mint_names_repositories(key: Key) -> None:
    if key in OWNER_WIDE:
        pytest.skip(OWNER_WIDE[key])
    assert not is_owner_wide(ALL[key]), (
        f"{key}: owner is set and repositories is not, so the token reaches "
        "every repo in the installation. Name the repositories, or add a "
        "reviewed OWNER_WIDE entry saying why it needs the fleet (FND-4902)."
    )


def test_exemptions_are_not_stale() -> None:
    """Every exemption names a mint that still needs it; the table only shrinks."""
    stale_owner_wide = sorted(
        k for k in OWNER_WIDE if k not in ALL or not is_owner_wide(ALL[k])
    )
    assert not stale_owner_wide, (
        f"OWNER_WIDE entries no longer needed: {stale_owner_wide}"
    )


@pytest.mark.parametrize("key", sorted(READ_ONLY_FLEET), ids=lambda k: ":".join(k))
def test_read_only_fleet_dashboard_is_read_scoped(key: Key) -> None:
    assert key in ALL, f"{key}: mint not found"
    assert key in OWNER_WIDE
    granted = permissions(ALL[key])
    assert set(granted) == READ_ONLY_FLEET[key]
    assert set(granted.values()) == {"read"}, f"{key}: {granted}"


def test_composite_actions_get_distinct_keys() -> None:
    """Every composite action file is ``action.yml``; a bare file name would
    let one action's mint overwrite another's and escape the checks."""
    foo = GITHUB / "actions" / "foo" / "action.yml"
    bar = GITHUB / "actions" / "bar" / "action.yml"
    assert file_key(foo) == "actions/foo/action.yml"
    assert file_key(foo) != file_key(bar)
    assert file_key(GITHUB / "workflows" / "renovate.yaml") == "renovate.yaml"


def test_detects_unscoped_and_owner_wide_mints() -> None:
    """Red-green: the shapes this guard exists for are caught; scoped ones pass."""
    text = """
jobs:
  j:
    steps:
      - id: bare
        uses: actions/create-github-app-token@v3
        with: {app-id: x, private-key: y, owner: atlanhq}
      - id: blank-repos
        uses: actions/create-github-app-token@v3
        with: {app-id: x, private-key: y, owner: atlanhq, repositories: " "}
      - id: current-repo
        uses: actions/create-github-app-token@v3
        with: {app-id: x, private-key: y, permission-contents: read}
      - id: scoped
        uses: actions/create-github-app-token@v3
        with:
          app-id: x
          private-key: y
          owner: atlanhq
          repositories: application-sdk
          permission-contents: read
      - id: not-a-mint
        uses: actions/checkout@v7
"""
    found = mints("x.yaml", yaml.safe_load(text))
    assert sorted(k[2] for k in found) == [
        "bare",
        "blank-repos",
        "current-repo",
        "scoped",
    ]
    by_id = {k[2]: step for k, step in found.items()}
    assert [i for i, s in by_id.items() if not permissions(s)] == [
        "bare",
        "blank-repos",
    ]
    assert [i for i, s in by_id.items() if is_owner_wide(s)] == [
        "bare",
        "blank-repos",
    ]
    assert permissions(by_id["scoped"]) == {"contents": "read"}
