"""The tiers prepare their jobs through one composite, and copy no steps (FND-6176).

The unit, integration and e2e tiers (``*-tests-reusable.yaml``) each used to
open with the same job prep: fetch ``install_apt_packages.py``, install the
caller's apt packages, check the app out, mint the scoped private-dependency
token, set up Java. The connector unit and integration actions each carried
the same setup-deps call and SDK repin, and two actions and two tiers each
carried the mask-then-write export of a JSON env payload. A fix to one copy had
to be made by hand in the others, and the copies had already drifted (e2e took
no ``java-version``, with nothing saying whether on purpose).

Now the prep is ``.github/actions/prepare-app-job``, the repin is a
``setup-deps`` input, and the export is ``.github/actions/export-extra-env``.
The properties each carries are pinned where they live (apt:
test_apt_packages_and_summary_parse.py; checkout:
test_setup_deps_checkout_wiring.py; mint: test_private_git_deps_wiring.py via
``_scoped_mint.py``; Java: test_test_jobs_lfs_java_wiring.py; export: the
export script's own test module, whose call-site audit counts any other
module that names it). This module pins the wiring, and the clone check that
keeps a new copy from growing back.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from _workflows import (
    ACTIONS,
    PREPARE_APP_JOB,
    PREPARE_ID,
    WORKFLOWS,
    action_call,
    job,
    load_action,
    load_workflow,
    steps,
)

#: (tier workflow, job id, the test composite it calls after the prep).
TIER_JOBS = [
    ("unit-tests-reusable.yaml", "unit", "connector-unit-tests"),
    ("integration-tests-reusable.yaml", "integration", "connector-integration-tests"),
    ("e2e-tests-reusable.yaml", "e2e", "sdr-e2e"),
]
TIER_IDS = [f"{wf}:{j}" for wf, j, _ in TIER_JOBS]

#: The order the composite runs its steps in: apt before the checkout (so
#: nothing it leaves lands in the tree under test), the mint after the
#: checkout it reads, Java last (it only sets JAVA_HOME and PATH).
PREPARE_STEPS = [
    "Install system packages (apt-packages)",
    "Checkout app",
    "Mint read-only token for private git dependencies",
    "Set up Java (java-version)",
]


# ── The composite ─────────────────────────────────────────────────────────────


def test_prepare_app_job_runs_its_steps_in_order() -> None:
    assert [s.get("name") for s in steps(load_action(PREPARE_APP_JOB))] == PREPARE_STEPS


def test_every_prepare_app_job_input_is_optional_and_off() -> None:
    """A tier passes only what it uses; the rest must be no-ops."""
    inputs = load_action(PREPARE_APP_JOB)["inputs"]
    assert {name: spec["default"] for name, spec in inputs.items()} == {
        "apt-packages": "",
        "java-version": "",
        "mint-token": "false",
        "app-id": "",
        "private-key": "",
    }
    assert not any(spec.get("required") for spec in inputs.values())


# ── The tiers call it ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(("workflow", "job_id", "tests"), TIER_JOBS, ids=TIER_IDS)
def test_each_tier_prepares_through_the_composite_before_its_tests(
    workflow: str, job_id: str, tests: str
) -> None:
    tier = job(load_workflow(workflow), job_id)
    prepare = action_call(tier, PREPARE_APP_JOB)
    assert "if" not in prepare, "the app checkout must run on every run"
    assert prepare["with"]["apt-packages"] == "${{ inputs.apt-packages }}"
    assert steps(tier).index(prepare) < steps(tier).index(action_call(tier, tests))


@pytest.mark.parametrize(("workflow", "job_id", "tests"), TIER_JOBS, ids=TIER_IDS)
def test_no_tier_carries_its_own_copy_of_the_prep(
    workflow: str, job_id: str, tests: str
) -> None:
    """No inline apt install, root app checkout, or Java setup beside the call."""
    for step in steps(job(load_workflow(workflow), job_id)):
        uses = str(step.get("uses", ""))
        assert "install_apt_packages" not in step.get("run", ""), step.get("name")
        assert not uses.startswith("actions/setup-java@"), step.get("name")
        if uses.startswith("actions/checkout@"):
            assert "repository" in (step.get("with") or {}), (
                f"{workflow}:{job_id} checks the app out beside prepare-app-job"
            )


def test_e2e_mints_its_own_token_on_every_leg() -> None:
    """e2e's mint stays in the job, later and ungated: the image build consumes
    the token on every leg, not only with private-git-deps (FND-4744). So it
    passes no mint-token, and nothing to mint with."""
    prepare = action_call(
        job(load_workflow("e2e-tests-reusable.yaml"), "e2e"), PREPARE_APP_JOB
    )
    assert prepare["with"] == {"apt-packages": "${{ inputs.apt-packages }}"}


@pytest.mark.parametrize(
    "action", ["connector-unit-tests", "connector-integration-tests"]
)
def test_the_test_actions_repin_through_setup_deps(action: str) -> None:
    """One repin step, in setup-deps, for both actions."""
    spec = load_action(action)
    deps = action_call(spec, "setup-deps")
    assert deps["with"]["application-sdk-ref"] == "${{ inputs.application-sdk-ref }}"
    assert not any("repin-application-sdk.sh" in s.get("run", "") for s in steps(spec))


def test_setup_deps_repins_only_on_a_dispatched_ref() -> None:
    spec = load_action("setup-deps")
    assert spec["inputs"]["application-sdk-ref"]["default"] == ""
    last = steps(spec)[-1]
    assert last["name"] == "Pin application-sdk to dispatched ref"
    assert last["if"] == "inputs.application-sdk-ref != ''"
    assert last["env"] == {"SDK_REF": "${{ inputs.application-sdk-ref }}"}
    assert "inputs." not in last["run"], "the ref reaches the script through env only"
    assert re.search(
        r'git_auth\.py" run -- uv sync --all-extras --all-groups', last["run"]
    )
    repin = (
        ACTIONS
        / "setup-deps"
        / "../connector-integration-tests/repin-application-sdk.sh"
    )
    assert repin.resolve().is_file()


def test_prepare_id_is_the_one_the_token_is_read_from() -> None:
    unit = job(load_workflow("unit-tests-reusable.yaml"), "unit")
    assert action_call(unit, PREPARE_APP_JOB)["id"] == PREPARE_ID


# ── Clone check ───────────────────────────────────────────────────────────────
# The issue's done-when: no block of CLONE_LINES or more identical lines between
# the three tiers' jobs, or between the two connector test actions' steps.
# Blank lines are dropped first (they carry nothing a fix would need to copy),
# and so is a composite's fixed `runs:` / `using: "composite"` / `steps:`
# header, which every composite must spell the same way.
# Interface declarations (`on:` / `inputs:`) are out of scope: each tier must
# declare every input it is forwarded, and test_tests_reusable_split.py pins
# that they are declared once in substance.

CLONE_LINES = 10

#: Steps that are still copied, by name, each with the issue that removes it
#: and the SHA-256 of the step's text (its lines, blank lines dropped and
#: dedented to the `- name:` line). Only a step whose name AND text match is
#: skipped, so the exception cannot hide a different step that takes the name;
#: editing the copied step means updating the digest here. The list only
#: shrinks.
KNOWN_COPIES = {
    # Its payload exists only in the step's own shell (captured from the fetch,
    # never the log), so it cannot be handed to export-extra-env; the fetch and
    # export need one composite of their own.
    "Fetch connector source credentials from dataforge": (
        "FND-6239",
        "8617d49a754055b98a5cbbd8169a9fffbbdf1729570f01357a5c81265adc8242",
    ),
}


def _steps_named(lines: list[str]) -> list[tuple[int, int, str]]:
    """(start, end, name) of every ``- name:`` step block in *lines*, which
    must be non-blank. The block runs until a line indented no deeper."""
    found: list[tuple[int, int, str]] = []
    for i, line in enumerate(lines):
        named = re.match(r"(\s*)- name: (.+)$", line)
        if not named:
            continue
        indent = len(named.group(1))
        end = i + 1
        while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
            end += 1
        found.append((i, end, named.group(2).strip()))
    return found


def _digest(block: list[str]) -> str:
    indent = len(block[0]) - len(block[0].lstrip())
    text = "\n".join(line[indent:] for line in block)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _non_blank(path: Path, key: str) -> list[str]:
    """The non-blank lines from the top-level ``key:`` to the end of the file
    (for ``runs``, from below its fixed ``steps:`` header)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"{key}:")
    if key == "runs":
        start = lines.index("  steps:", start) + 1
    return [line for line in lines[start:] if line.strip()]


def _is_known_copy(name: str, block: list[str]) -> bool:
    known = KNOWN_COPIES.get(name)
    return known is not None and _digest(block) == known[1]


def _without_known_copies(lines: list[str]) -> list[str]:
    """*lines* less every step that is a KNOWN_COPIES entry, name and text."""
    skipped: set[int] = set()
    for start, end, name in _steps_named(lines):
        if _is_known_copy(name, lines[start:end]):
            skipped.update(range(start, end))
    return [line for i, line in enumerate(lines) if i not in skipped]


def _section(path: Path, key: str) -> list[str]:
    return _without_known_copies(_non_blank(path, key))


def _clones(files: dict[str, list[str]], size: int = CLONE_LINES) -> list[str]:
    """Every window of ``size`` identical lines found in two or more files."""
    seen: dict[tuple[str, ...], set[str]] = {}
    for name, lines in files.items():
        for i in range(len(lines) - size + 1):
            seen.setdefault(tuple(lines[i : i + size]), set()).add(name)
    return sorted(
        f"{sorted(where)}: {window[0].strip()}"
        for window, where in seen.items()
        if len(where) > 1
    )


TIER_FILES = (
    "unit-tests-reusable.yaml",
    "integration-tests-reusable.yaml",
    "e2e-tests-reusable.yaml",
)


def _tier_jobs() -> dict[str, list[str]]:
    return {wf: _section(WORKFLOWS / wf, "jobs") for wf in TIER_FILES}


def _test_actions() -> dict[str, list[str]]:
    return {
        a: _section(ACTIONS / a / "action.yaml", "runs")
        for a in ("connector-unit-tests", "connector-integration-tests")
    }


def test_the_tiers_share_no_block_of_steps() -> None:
    assert _clones(_tier_jobs()) == []


def test_the_test_actions_share_no_block_of_steps() -> None:
    assert _clones(_test_actions()) == []


def _known_copy_holders(name: str) -> list[list[str]]:
    """The text of every step called *name* in the three tiers' jobs."""
    return [
        lines[start:end]
        for lines in _tier_lines().values()
        for start, end, found in _steps_named(lines)
        if found == name
    ]


def _tier_lines() -> dict[str, list[str]]:
    return {wf: _non_blank(WORKFLOWS / wf, "jobs") for wf in TIER_FILES}


@pytest.mark.parametrize("name", sorted(KNOWN_COPIES))
def test_every_known_copy_is_still_the_pinned_copy(name: str) -> None:
    """Each step of that name is the pinned text, in two tiers or more. A step
    that drifted from the digest is scanned, not skipped, so this fails first
    and says why; one that is gone or no longer copied is a stale entry."""
    holders = _known_copy_holders(name)
    assert len(holders) >= 2, f"{name!r} is no longer copied: drop it"
    for block in holders:
        assert _digest(block) == KNOWN_COPIES[name][1], (
            f"{name!r} no longer matches its pinned text. If it is still the "
            "copy FND-6239 removes, update the digest; otherwise drop the entry"
        )


def test_a_step_that_only_borrows_a_known_name_is_still_scanned() -> None:
    """Red-green: a copied block renamed to a KNOWN_COPIES name is not skipped."""
    name = next(iter(KNOWN_COPIES))
    borrowed = [f"      - name: {name}"] + [
        f"        run: echo copied line {i}" for i in range(CLONE_LINES)
    ]
    files = _tier_jobs()
    files["unit-tests-reusable.yaml"] = _without_known_copies(
        files["unit-tests-reusable.yaml"] + borrowed
    )
    files["e2e-tests-reusable.yaml"] = _without_known_copies(
        files["e2e-tests-reusable.yaml"] + borrowed
    )
    assert _clones(files), "a borrowed name hid a copied block"


def test_the_clone_check_catches_the_copy_this_issue_removed() -> None:
    """Red-green: put the old inline prep back in two tiers and it is found."""
    old_prep = [
        "      - name: Fetch install_apt_packages.py from SDK",
        "        if: inputs.apt-packages != ''",
        "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
        "        with:",
        "          repository: atlanhq/application-sdk",
        "          ref: ${{ job.workflow_sha }}",
        "          sparse-checkout: .github/scripts/install_apt_packages.py",
        "          sparse-checkout-cone-mode: false",
        "          path: .sdk-apt",
        "          persist-credentials: false",
    ]
    files = _tier_jobs()
    files["unit-tests-reusable.yaml"] += old_prep
    files["e2e-tests-reusable.yaml"] += old_prep
    found = _clones(files)
    assert found and all("Fetch install_apt_packages.py" in f for f in found), found
