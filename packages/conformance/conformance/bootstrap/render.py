"""Bootstrap template rendering — jinja2-based renderer for standard CI workflow shims.

Templates live alongside this module in ``bootstrap/templates/``.  The jinja2
environment uses custom delimiters (``<< >>``) so GitHub Actions ``${{ ... }}``
expressions pass through untouched.

Usage::

    from conformance.bootstrap.render import MANAGED_WORKFLOWS, render

    # Render a static template (no substitution needed)
    content = render("conformance.yaml")

    # Render a parameterised template
    content = render("build-and-publish.yaml", unit_tests_workflow="tests.yaml")
"""

from __future__ import annotations

import importlib.resources as _ir
from typing import NamedTuple

import jinja2

# Custom delimiters avoid collision with GitHub Actions ${{ ... }} expressions.
# Everything that looks like {{ ... }} in YAML is passed through as literal text.
_ENV = jinja2.Environment(
    loader=None,  # templates loaded manually via importlib.resources
    variable_start_string="<< ",
    variable_end_string=" >>",
    block_start_string="<% ",
    block_end_string=" %>",
    comment_start_string="<# ",
    comment_end_string=" #>",
    autoescape=False,
    keep_trailing_newline=True,
    undefined=jinja2.StrictUndefined,
)

# All managed CI workflow filenames written by ``bootstrap`` (relative to
# ``.github/workflows/``).  The C002 drift check iterates this registry.
MANAGED_WORKFLOWS: tuple[str, ...] = (
    "conformance.yaml",
    "checks.yml",
    "commits.yaml",
    "release-gate.yaml",
    # The connector reviewer (FND-5317): an AI review of a pull request, run
    # when someone comments `/review`. It replaces the mothership review gate,
    # `connector-review-gate.yaml`, which is now in RETIRED_FILES.
    "connector-reviewer.yaml",
    "release.yaml",
    "tag-and-publish.yaml",
    "vulnerability-scan.yml",
    "build-and-publish.yaml",
    "stale.yml",
    "generated-freshness.yaml",
    # The `/e2e` and `/gate-check` comment commands (FND-3839), which replace
    # the `e2e` / `gate-check` PR labels.
    "test-commands.yaml",
)

# Opt-in managed shim (FND-3336): installed only under ``bootstrap
# --sarif-upload true``, and removed on any other run. Uploading SARIF to a
# private repo's Security tab needs GitHub Advanced Security, which the org
# does not buy, so on the private fleet this workflow's five-leg matrix only
# ever probed, skipped the upload and billed five jobs per merge to main. The
# public repos keep it: their runners are free and their Security tab is the
# one place the upload shows anything. Nothing else reads its output — the
# conformance dashboard downloads the SARIF artifacts from the Conformance run
# itself. Not a RETIRED_FILES entry because it is not retired everywhere; the
# reusable and ``probe_code_scanning.py`` stay, the probe still guarding a
# private repo that keeps an old copy.
SARIF_UPLOAD_WORKFLOW = "conformance-upload-sarif.yaml"

# Workflow shims bootstrap once managed and now actively removes (relative to
# ``.github/workflows/``).  A retired name must be deleted rather than merely
# dropped from ``MANAGED_WORKFLOWS``: bootstrap wrote these files into every
# consumer repo, so dropping the template alone leaves ~54 copies behind, each
# still firing on every PR.  ``bootstrap`` deletes them on its next run and
# C002 reports any that are still present, so the retirement propagates by the
# same path that installed them.
#
# ``docstring-coverage.yaml`` (FND-381): its shim called
# ``atlanhq/application-sdk/.github/workflows/docstring-coverage.yaml@main``,
# which never existed — docstring coverage lives here as a *composite action*
# (``.github/actions/docstring-coverage/``), not a reusable workflow, so the
# shim's shape was wrong outright.  Every call therefore failed at startup:
# conclusion ``failure``, zero jobs, no check run, no logs.  Retired rather
# than repointed — the check is not wanted on connectors.
#
# ``auto-fix.yml``: an ``issue_comment`` shim gated on a ``/fix-vulnerabilities``
# comment. Every PR comment (mostly Renovate's) queued a run that the job-level
# ``if`` then skipped — hundreds of skipped runs per repo, no real invocations.
# Retired as noise, and its reusable workflow is gone from application-sdk.
#
# ``update-dashboard.yml`` (FND-3337): a ``workflow_run`` shim on Vulnerability
# Scan, Build & Publish and Conformance that pushed this repo's rows to the
# security, conformance and test-readiness dashboards. Every merge to main
# fired it up to three times with up to three jobs each. Those dashboards are
# now pulled for the whole fleet by application-sdk's scheduled
# ``update-fleet-dashboards.yaml``, so the per-repo push has nothing left to do.
# Its reusable stays in application-sdk until C002 reports zero copies of the
# shim (see ``RETIRED_SHIM_REUSABLES`` below).
#
# ``renovate-auto-approve.yml``: a ``workflow_run`` shim that posted an
# atlan-ci approval on green Renovate and resync PRs, to satisfy a
# code-owner review rule. No app repo's ruleset requires an approval, so it
# unblocked nothing, and every Renovate push fired it once per required-check
# workflow, each run spending the ``ORG_PAT_GITHUB`` rate limit. Only
# application-sdk requires the approval; it keeps its own caller and the
# reusable, which are not bootstrap-managed.
#
# ``porter-bundle-cnab.yaml``: never bootstrap-managed. It came in with the
# original app template. It pins ``runs-on: [self-hosted, phoenix]`` and no
# such runner picks up jobs from app repos, so every push to main queues a run
# that the next push cancels: about 99 of the last 100 runs in each consumer
# that carries it ended cancelled, and none succeeded. It could not succeed
# even with a runner, because it runs ``porter build`` and none of those repos
# has a
# ``porter.yaml``. Releases go through ``build-and-publish.yaml``. Its helper
# ``.github/scripts/registry-login.sh`` is left alone on purpose: a repo
# outside bootstrap still calls it from another workflow, and an orphaned
# script costs nothing.
#
# ``.github/dependabot.yml`` / ``.yaml``: never bootstrap-managed, but
# superseded by it. Some apps hand-added a Dependabot config for ``pip`` and
# ``github-actions`` before adopting the Renovate preset, which covers both
# ecosystems, so every action and Python bump arrived twice — once from each
# bot. Bootstrap always leaves a ``renovate.json`` behind (scaffolded when
# absent), so removing the Dependabot config here can never leave a repo with
# no dependency updater. Dependabot *security* updates are a repository
# setting, not this file, and are unaffected.
#
# ``connector-review-gate.yaml`` and ``.github/scripts/connector_review_gate.py``
# (FND-5317): the mothership review gate. The workflow ran the script on every
# pull request and review event to check that the mothership reviewer had
# approved. The connector reviewer (``connector-reviewer.yaml``) replaces that
# reviewer and posts its own ``connector-reviewer`` commit status, so the gate
# has nothing left to read. The workflow was inline and called no
# application-sdk reusable. The rest of the mothership kit lived outside
# ``.github/`` and is retired through ``RETIRED_CONNECTOR_REVIEW_FILES`` below.
#
# ``.github/scripts/release_gate.py`` (FND-5321): the Release Gate's decision,
# vendored so ``release-gate.yaml`` ran the pull request's own copy, which a
# pull request could edit. The shim now checks the script out of
# application-sdk at ``main`` and runs it from there, so the vendored copy has
# nothing left to do. The workflow itself stays managed.
#
# ``dep-cooldown.yml``: never bootstrap-managed. A per-repo caller of
# ``atlanhq/.github``'s ``reusable-dep-cooldown.yml`` that enforced the
# dependency release-age window. The GitHub Security App now enforces the
# cooldown (its ``checks/dep-cooldown`` run), so the caller only spent a
# runner job per PR. Retired here so the removal reaches every repo that
# carries a copy without a hand-raised PR per repo.
#
# ``security-review.yml``, ``security-review-agent.yml`` and
# ``code-review-agent.yml``: never bootstrap-managed. Hand-added callers of the
# mothership reviewers (``atlanhq/mothership``'s ``security-review-reusable.yml``
# and ``pr-reviewer-reusable.yml`` at ``@beta``) that ran on every pull request.
# The connector reviewer (``connector-reviewer.yaml``, FND-5317) replaces the
# mothership reviewers, and none of the three was a required check, so each
# only spent a runner job and posted a second review per pull request. They
# called no application-sdk reusable.
#
# ``claude-review.yml``, ``claude-code-review.yml`` and ``codex-review.yml``:
# never bootstrap-managed. Per-repo AI reviewers some apps added by hand
# (inline ``anthropics/claude-code-action`` or Codex jobs). Retired for the same
# reason: the connector reviewer is the one reviewer every app runs, and it is
# installed by the same bootstrap run that removes these. ``claude.yml`` (the
# general ``@claude`` assistant on issues and comments) is not a reviewer and
# is left alone.
#
# ``e2e-pr-init-check.yaml`` and ``e2e-tests-feature.yaml``: never
# bootstrap-managed. Hand-copied per-repo callers of
# ``atlanhq/marketplace-releases``' ``e2e-pr-init.yaml`` and
# ``e2e-app-test.yaml``, the dev-tenant Playwright path. The first runs on
# every pull request to post a ``Playwright E2E — Feature Branch`` status
# that stays pending and a tenant-availability comment, and fails on about a
# quarter of runs. The second fires on every PR comment to look for a
# ``/trigger-dev-tenant-tests`` command. Measured 2026-11-26 across the 16
# app repos carrying them: neither status is required by any repo's
# rules, no human comment issued the command on any of the last 100 pull
# requests that mention it (every mention is the bot's own availability
# comment), and every comment-triggered run in each repo's last 100 was
# skipped. The managed ``tests.yaml`` e2e tier is the e2e path these repos
# run. The Playwright specs themselves live elsewhere and are untouched.
#
# ``update-deps.yml``: never bootstrap-managed. A hand-written weekly job
# that ran ``uv sync --upgrade --all-groups`` and opened a lock-bump PR with
# a shared org PAT. The upgrade has no release-age bound, so it bypasses the
# dependency cooldown, and it duplicates the Renovate preset bootstrap
# always leaves behind in ``renovate.json``.
#
# Retirements are repo-root-relative so the same mechanism can remove a
# previously-managed hook or script, or a config bootstrap supersedes, not
# only a workflow.
RETIRED_FILES: tuple[str, ...] = (
    ".github/workflows/docstring-coverage.yaml",
    ".github/workflows/auto-fix.yml",
    ".github/workflows/update-dashboard.yml",
    ".github/workflows/renovate-auto-approve.yml",
    ".github/workflows/porter-bundle-cnab.yaml",
    ".github/workflows/connector-review-gate.yaml",
    ".github/workflows/dep-cooldown.yml",
    ".github/workflows/security-review.yml",
    ".github/workflows/security-review-agent.yml",
    ".github/workflows/code-review-agent.yml",
    ".github/workflows/claude-review.yml",
    ".github/workflows/claude-code-review.yml",
    ".github/workflows/codex-review.yml",
    ".github/workflows/e2e-pr-init-check.yaml",
    ".github/workflows/e2e-tests-feature.yaml",
    ".github/workflows/update-deps.yml",
    ".github/scripts/connector_review_gate.py",
    ".github/scripts/release_gate.py",
    ".github/dependabot.yml",
    ".github/dependabot.yaml",
)
RETIRED_WORKFLOWS: tuple[str, ...] = tuple(
    path.removeprefix(".github/workflows/")
    for path in RETIRED_FILES
    if path.startswith(".github/workflows/")
)

# Retired files that are not workflows and that C002 still reports while a
# copy is on disk. Each one was a ``MANAGED_ACTION_FILES`` entry, so C002
# reported it as absent while it was managed and reports it as retired now.
# The Dependabot configs are in ``RETIRED_FILES`` but not here: bootstrap never
# installed them, and C002 has never reported them.
RETIRED_ACTION_FILES: tuple[str, ...] = (
    ".github/scripts/connector_review_gate.py",
    ".github/scripts/release_gate.py",
)

# Retiring a shim and retiring the application-sdk reusable it called are two
# steps, in that order (FND-4654). Bootstrap deletes a retired shim only when a
# consumer next runs it, so copies linger for weeks. Each lingering copy still
# calls the reusable, and a call to a reusable that no longer exists fails at
# startup on every trigger. So the reusable stays until C002 (which reports
# every retired shim still on disk) shows zero copies across the fleet.
#
# ``auto-fix.yml`` is why this registry exists: its reusable was deleted
# while 8 app clones still carried the shim, and those apps fail at startup on
# every PR comment until they resync.
#
# ``.github/scripts/tests/test_reusable_retirement.py`` enforces the order:
# every retired workflow in ``RETIRED_FILES`` must appear in exactly one of
# the two tables below, and each reusable named here must still exist in
# application-sdk unless ``DELETED_RETIRED_REUSABLES`` records a zero-copy
# deletion (or it is the one historical ``PREMATURE_REUSABLE_DELETIONS`` entry).
#
# Retired shim (relative to ``.github/workflows/``) -> the application-sdk
# reusable workflow it called.
RETIRED_SHIM_REUSABLES: dict[str, str] = {
    "auto-fix.yml": "auto-fix-vulnerabilities.yaml",
    "update-dashboard.yml": "update-dashboard.yaml",
    # application-sdk keeps this reusable for its own caller; it is not a
    # retirement candidate.
    "renovate-auto-approve.yml": "renovate-auto-approve-reusable.yml",
}

# Retired workflows that never called an application-sdk reusable, with why.
RETIRED_SHIMS_WITHOUT_REUSABLE: dict[str, str] = {
    "docstring-coverage.yaml": "its target reusable never existed",
    "porter-bundle-cnab.yaml": "never bootstrap-managed; called no SDK reusable",
    "connector-review-gate.yaml": (
        "an inline job that ran the vendored connector_review_gate.py; called"
        " no SDK reusable"
    ),
    "dep-cooldown.yml": (
        "never bootstrap-managed; called atlanhq/.github's"
        " reusable-dep-cooldown.yml, not an SDK reusable"
    ),
    "e2e-pr-init-check.yaml": (
        "never bootstrap-managed; called marketplace-releases'"
        " e2e-pr-init.yaml, not an SDK reusable"
    ),
    "e2e-tests-feature.yaml": (
        "never bootstrap-managed; called marketplace-releases'"
        " e2e-app-test.yaml, not an SDK reusable"
    ),
    "update-deps.yml": "never bootstrap-managed; an inline job, called no SDK reusable",
    "security-review.yml": (
        "never bootstrap-managed; called atlanhq/mothership's"
        " security-review-reusable.yml, not an SDK reusable"
    ),
    "security-review-agent.yml": (
        "never bootstrap-managed; called atlanhq/mothership's"
        " security-review-reusable.yml, not an SDK reusable"
    ),
    "code-review-agent.yml": (
        "never bootstrap-managed; called atlanhq/mothership's"
        " pr-reviewer-reusable.yml, not an SDK reusable"
    ),
    "claude-review.yml": (
        "never bootstrap-managed; an inline claude-code-action review job,"
        " called no SDK reusable"
    ),
    "claude-code-review.yml": (
        "never bootstrap-managed; an inline claude-code-action review job,"
        " called no SDK reusable"
    ),
    "codex-review.yml": (
        "never bootstrap-managed; an inline Codex review job, called no SDK reusable"
    ),
}


class ReusableDeletion(NamedTuple):
    """The C002 fleet count that allowed a retired shim's reusable to go."""

    # Copies of the retired shim C002 found across the fleet. Must be 0.
    c002_copies: int
    # ISO date the count was taken, e.g. "2026-12-01".
    counted_on: str
    # Where the count came from: the fleet ledger query or report, by name.
    source: str


# Reusable (relative to application-sdk's ``.github/workflows/``) -> the
# count that allowed its deletion. Add an entry in the same PR that deletes
# the reusable. An entry is history; never remove one.
DELETED_RETIRED_REUSABLES: dict[str, ReusableDeletion] = {}

# Reusables deleted before C002 reported zero copies. Closed: the test pins
# this to exactly the entries below, so it cannot become a way around
# ``DELETED_RETIRED_REUSABLES``.
PREMATURE_REUSABLE_DELETIONS: dict[str, str] = {
    "auto-fix-vulnerabilities.yaml": (
        "Deleted 2026-11-03 (#4717) with no C002 count: 8 app clones still "
        "carried auto-fix.yml and fail at startup until they resync."
    ),
}

# Non-workflow files that must also be vendored into every consumer repo,
# keyed by (repo-root-relative dest path, template filename in templates/).
#
# ``conformance-reusable.yaml`` references the first two via a local
# ``uses: ./...`` step and a ``$GITHUB_ACTION_PATH``-relative script path.
# GitHub resolves both against the *caller's* checkout, not application-sdk's
# — so every consumer app needs its own copy or the C/D-series (and any other
# series whose changed-files filter matches) legs fail with "Can't find
# action.yml" the first time they actually run. Static templates (no per-repo
# params), always-overwrite like MANAGED_WORKFLOWS.
#
# ``probe_code_scanning.py`` is here for the same reason at one remove:
# ``conformance-upload-sarif.yaml`` invokes it from the consumer's own
# checkout to decide whether the repo can accept a SARIF upload at all
# (FND-1149). It lives in a script rather than in that workflow's ``run:``
# because docs/standards/ci.md forbids conditional logic in inlined shell —
# untestable branches, and this file is force-written fleet-wide.
#
# Because these are always-overwrite, they have to satisfy the *caller's*
# linters, not just this repo's: a consumer whose pre-commit rejects one of
# them cannot fix it, since the next bootstrap run reverts the fix. FND-445
# was exactly that — the vendored Python script failed pydocstyle ``D`` and
# got re-wrapped by ``ruff format`` at a 100-column line length, leaving a
# connector with a permanently red pre-commit and ``checks.yml``.
# ``tests/test_bootstrap_scaffold_lint.py`` holds that line for every
# force-written artifact: the template-rendered ones (these plus the
# MANAGED_WORKFLOWS shims and the remediate SKILL.md) under a config
# stricter than this repo's, and ``.github/ci-system-deps.txt``, whose
# bytes come from the ``--system-deps`` flag rather than a template,
# separately. Keep new templates inside it.
#
# Each entry is a byte copy of the same path in application-sdk, which runs
# that copy itself and tests it under ``.github/scripts/tests``. The two are
# kept equal by ``tests/test_bootstrap.py::
# test_managed_action_template_matches_canonical_source``, which fails when
# either copy is edited alone, so the template ships what those tests cover.
MANAGED_ACTION_FILES: tuple[tuple[str, str], ...] = (
    (
        ".github/actions/run-conformance-detect/action.yaml",
        "run-conformance-detect-action.yaml",
    ),
    (".github/scripts/build_conformance_args.py", "build_conformance_args.py"),
    (".github/scripts/probe_code_scanning.py", "probe_code_scanning.py"),
)

# The connector review kit: what ``bootstrap --connector-review-kit``, or the
# ``bootstrap --resync`` that implies it, keeps in a repo besides the workflow
# shims. Since FND-5317 that is the connector reviewer's local side: the
# managed review block in ``CLAUDE.md`` (and ``AGENTS.md`` where one exists),
# and the repository's own principles folder. The kit also takes out what the
# mothership reviewer left behind, which is the rest of this section.
#
# The principles folder's README, as (destination, template). Write-if-absent:
# the folder belongs to the repository, so bootstrap creates the README once
# and never rewrites it.
CONNECTOR_REVIEWER_PRINCIPLES_README: tuple[str, str] = (
    ".github/connector-reviewer/principles/README.md",
    "connector-reviewer-principles-readme.md",
)

# Files earlier kits installed, removed when the kit is requested. A bare run
# leaves them alone, as it leaves all local Claude configuration alone.
#
# The first three were the marker and the PreToolUse gate. They were
# self-attestation: an agent could write PASS without proving review.
#
# The rest are the mothership kit (FND-5317): the rule-fetch script, the
# SessionStart reminder, the local review skill, and the file that opted the
# repository into the mothership reviewer. The reminder's entry in
# ``.claude/settings.json`` goes in the same run, so no hook is left pointing
# at a deleted script.
RETIRED_CONNECTOR_REVIEW_FILES: tuple[str, ...] = (
    "scripts/write-connector-review-marker.sh",
    ".claude/hooks/check-review-before-commit.sh",
    ".claude/hooks/review-rules-freshness.sh",
    "scripts/fetch-review-rules.sh",
    ".claude/hooks/connector-review-reminder.sh",
    ".claude/skills/connector-review/SKILL.md",
    ".mothership/reviewer.yaml",
)

# The review rules the repository kept for the mothership reviewer: a
# ``MANIFEST.yaml`` and a ``rules/`` folder of Markdown files. Every repository
# reviews against its own principles now, so the kit removes this whole folder,
# real rules included, and nothing else under ``.mothership/``.
LOCAL_REVIEW_RULES_DIR = ".mothership/review-rulesets/connector-app"


def _load_template(name: str) -> str:
    """Read a template file from the embedded templates directory."""
    pkg = _ir.files("conformance.bootstrap") / "templates"
    return (pkg / name).read_text(encoding="utf-8")


# Templates that are byte-for-byte vendored copies of files living elsewhere
# (action.yaml / shell scripts) and never take substitution variables. These
# skip the jinja env entirely rather than relying on "just don't define any
# << >> vars" — vendored scripts legitimately contain bash constructs like
# the here-string operator (`<<<`) that collide with our custom `<< `
# variable-start delimiter (Jinja matches it starting at the *second* `<`,
# then fails deep in the following line looking for the closing ` >>`).
_STATIC_TEMPLATES: frozenset[str] = frozenset(
    [
        *(template_name for _, template_name in MANAGED_ACTION_FILES),
        # Prose with ``<placeholder>`` text in it, and no substitution.
        CONNECTOR_REVIEWER_PRINCIPLES_README[1],
    ]
)


def render(
    name: str,
    *,
    unit_tests_workflow: str = "tests.yaml",
    app_name: str = "app",
    app_image_name: str = "",
    enable_e2e: str = "true",
    services_script: str = "",
    system_deps: str = "",
    exit_zero: str = "false",
    automerge: str = "true",
    unit_coverage_fail_under: str = "",
    use_ghcr_base: str = "",
    vuln_scan_lfs: str = "",
    build_publish_lfs: str = "",
    conformance_private_git_deps: str = "",
    release_private_git_auth: str = "",
    build_publish_private_git_auth: str = "",
    build_publish_apt_packages: str = "",
    checks_private_git_deps: str = "",
    force_external_runtime: str = "",
    secrets_block: str = "",
    test_paths_block: str = "",
    pytest_args_block: str = "",
    timeout_minutes: str = "",
    apt_packages: str = "",
    private_git_deps: str = "",
    git_lfs_skip_smudge: str = "",
    lfs: str = "",
    test_lfs: str = "",
    java_version: str = "",
    health_check_timeout_seconds: str = "",
    container_health_timeout_seconds: str = "",
    runtime_sdk_ref: str = "",
    harness_sdk_ref: str = "",
    e2e_test_path: str = "",
    source_available: str = "",
    source_available_overrides: str = "",
    serve_handler_routes: str = "",
    dataforge_datasource: str = "",
    dataforge_mode: str = "",
    dataforge_env_tier: str = "",
    dataforge_output_prefix: str = "",
    dataforge_hermetic_fallback: str = "",
    dataforge_lifecycle: str = "",
    two_store: str = "true",
) -> str:
    """Render template *name* with the given substitution variables.

    For static templates (no ``<< >>`` variables) this is a plain file read.
    Parameterised templates:

    - ``build-and-publish.yaml``: ``unit_tests_workflow`` (default ``"tests.yaml"``)
      and ``use_ghcr_base`` (default ``""`` — no line, so the SDK's own default
      applies; ``"true"`` renders the opt-in as a bare
      ``use_ghcr_base: true``), plus ``build_publish_apt_packages`` (default
      ``""`` — no line; a package list renders the certify gate's
      ``apt_packages: "<packages>"``). Same same-line ``<% if %>`` hugging as
      ``checks.yml`` below, for the same reason: an un-taken block on its own
      lines would leave a blank line and read as C002 drift in every repo that
      hasn't opted in.
    - ``conformance.yaml``: ``exit_zero`` (default ``"false"``; set to ``"true"``
      for soft-enforcement rollouts where violations are tracked but do not block
      merges — flip to ``"false"`` when the app is ready for hard gating).
    - ``checks.yml``: ``system_deps`` (default ``""`` — no
      system-dependency step; supply a space-separated apt package list to
      render the reusable's ``system_deps`` input, which installs it before
      ``setup-deps``, for a repo whose dependencies build from sdist and need C
      headers on the runner). The reusable installs it through
      ``.github/scripts/install_apt_packages.py``, which fails the job on any
      token that is not a plain Debian package name (no version pins). Its
      ``<% if %>``/``<% endif %>`` tags deliberately hug the content on the same
      line: on their own lines an un-taken block would still leave its trailing
      newline, and that one blank line would read as C002 drift in every
      already-bootstrapped repo. ``test_bootstrap`` locks the empty render
      byte-for-byte.
    - ``renovate.json``: ``automerge`` (default ``"true"``; set to ``"false"``
      to disable Renovate auto-merge during initial rollouts — the preset's
      ``automerge: true`` packageRules are overridden by a catch-all rule so
      PRs are raised and CI-gated but humans must click merge).
    - ``tests.yaml``: ``app_name`` (default ``"app"``), ``app_image_name``
      (default derived as ``"atlan-<app_name>-app"``), ``enable_e2e``
      (default ``"true"``), ``services_script`` (default ``""`` — renders the
      services-script line commented out; supply a path to render it active),
      ``unit_coverage_fail_under`` (default ``""`` — no line, so the SDK's own
      floor applies; supply a percent to render this app's higher floor, hugged
      onto the same line as its ``<% if %>`` tags like ``checks.yml``'s step so
      the no-override render is unchanged). The coverage line renders bare and
      as the first entry of the ``with:`` block — deliberately the exact shape
      the apps that already raised their floor hand-wrote, so those files match
      this canonical instead of reporting C002 drift for having opted up. A
      surrounding explanatory comment, or any other position, would guarantee
      the mismatch.  ``force_external_runtime`` (default ``""`` — no line;
      ``"true"`` renders a bare ``force-external-runtime: true`` immediately
      after the coverage line) and ``secrets_block`` (default ``""`` — renders
      the canonical ``secrets: inherit``; supply a verbatim block, as
      ``bootstrap.extract.extract_secrets_block`` reads one off disk, to render
      an app's explicit ``secrets:`` mapping in its place) are the two values
      FND-604 added, hugged onto their tags' lines for the same byte-identity
      reason.  ``secrets_block`` carries no trailing newline of its own — the
      template's line supplies it, so the no-override render is unchanged.

      FND-1143 adds a slot for every remaining input of
      ``tests-reusable.yaml``, in one ``<% endif %><% if … %>`` chain between
      ``app-image-name`` and the ``enable-e2e`` block: ``test_paths_block``,
      ``pytest_args_block``, ``timeout_minutes``, ``apt_packages``,
      ``private_git_deps``, ``git_lfs_skip_smudge``, ``lfs`` (the e2e
      image-build checkout's LFS fetch, distinct from the smudge skip),
      ``test_lfs`` and ``java_version`` (the Unit and Integration jobs'
      LFS checkout and JDK),
      ``health_check_timeout_seconds``,
      ``container_health_timeout_seconds``, ``runtime_sdk_ref``,
      ``harness_sdk_ref``, ``e2e_test_path``, ``source_available``,
      ``source_available_overrides`` (FND-1865 — the per-suite overrides of
      the repo-wide ``source-available``), ``serve_handler_routes``
      and the six ``dataforge_*`` values.  All default ``""`` — no line, so the reusable's
      own default applies — and the chain emits nothing at all when every one
      of them is empty, which is what keeps the no-override render
      byte-identical to the pre-FND-1143 one for the whole bootstrapped fleet.

      Why the whole set rather than the five ``dataforge_*`` ones FND-1143 was
      filed about: a slot is what makes a declaration *preservable*, so an
      input with no slot freezes any repo that passes it — ``--resync`` refuses
      the whole file rather than delete the line (FND-604), and every
      structural update the template carries is withheld with it.  At the time
      this landed that was 25 of the 80 connector repos with a ``tests.yaml``,
      across 13 different inputs; the four nobody had declared yet
      (``source-available``, ``container-health-timeout-seconds``,
      ``runtime-sdk-ref``, ``harness-sdk-ref``) are slotted too so the next
      repo to need one does not re-open the trap.

      ``test_paths_block`` and ``pytest_args_block`` are verbatim splices
      rather than values, for the reason ``secrets_block`` is: both inputs are
      written as ``>-`` block scalars in the wild (a folded list of pytest
      target paths, a folded argument line), and a value-shaped param would
      read the scalar *header* back as the value.  Like ``secrets_block`` they
      carry their own key and indentation and no trailing newline.  Every other
      new param is a single value, quoted or bare in the spelling the fleet
      hand-wrote it (bare for the numeric and boolean inputs, quoted for the
      strings).

      ``two_store`` (FND-3656) is the one slot outside that chain: the line is
      rendered on every file, so its default is ``"true"`` — ADR-0014's SDR
      posture — and a repo's own ``false`` (an app with no SDR boundary for
      the check to observe) is read back and re-emitted rather than reset.
    - ``.gitignore``: static template, no substitution.

    All other keyword arguments are accepted but unused, so callers can pass
    the full variable set without knowing which template is parametric.
    """
    raw = _load_template(name)
    if name in _STATIC_TEMPLATES:
        return raw

    # Derive app_image_name from app_name if not supplied.
    if not app_image_name:
        app_image_name = f"atlan-{app_name}-app"

    tmpl = _ENV.from_string(raw)
    return tmpl.render(
        unit_tests_workflow=unit_tests_workflow,
        app_name=app_name,
        app_image_name=app_image_name,
        enable_e2e=enable_e2e,
        services_script=services_script,
        system_deps=system_deps,
        exit_zero=exit_zero,
        automerge=automerge,
        unit_coverage_fail_under=unit_coverage_fail_under,
        use_ghcr_base=use_ghcr_base,
        vuln_scan_lfs=vuln_scan_lfs,
        build_publish_lfs=build_publish_lfs,
        conformance_private_git_deps=conformance_private_git_deps,
        release_private_git_auth=release_private_git_auth,
        build_publish_private_git_auth=build_publish_private_git_auth,
        build_publish_apt_packages=build_publish_apt_packages,
        checks_private_git_deps=checks_private_git_deps,
        force_external_runtime=force_external_runtime,
        secrets_block=secrets_block,
        test_paths_block=test_paths_block,
        pytest_args_block=pytest_args_block,
        timeout_minutes=timeout_minutes,
        apt_packages=apt_packages,
        private_git_deps=private_git_deps,
        git_lfs_skip_smudge=git_lfs_skip_smudge,
        lfs=lfs,
        test_lfs=test_lfs,
        java_version=java_version,
        health_check_timeout_seconds=health_check_timeout_seconds,
        container_health_timeout_seconds=container_health_timeout_seconds,
        runtime_sdk_ref=runtime_sdk_ref,
        harness_sdk_ref=harness_sdk_ref,
        e2e_test_path=e2e_test_path,
        source_available=source_available,
        source_available_overrides=source_available_overrides,
        serve_handler_routes=serve_handler_routes,
        dataforge_datasource=dataforge_datasource,
        dataforge_mode=dataforge_mode,
        dataforge_env_tier=dataforge_env_tier,
        dataforge_output_prefix=dataforge_output_prefix,
        dataforge_hermetic_fallback=dataforge_hermetic_fallback,
        dataforge_lifecycle=dataforge_lifecycle,
        two_store=two_store,
    )
