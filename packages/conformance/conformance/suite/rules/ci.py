"""CI/workflow supply-chain rule definitions (C-series)."""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import (
    EnforcementTier,
    FixLocus,
    RuleScope,
)

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="C001",
        canonical_reference=(
            "atlan-metabase-app .github/workflows/checks.yml — a thin caller whose one "
            "`uses:` is `atlanhq/application-sdk/.github/workflows/checks-reusable.yaml@main`; "
            "its header says the third-party action pins live in that SDK reusable, not in "
            "the app. Every `uses:` in the three reference apps is an atlanhq/ ref (exempt) "
            "or a local ./ action, so no mutable third-party pin is left to drift."
        ),
        fix_locus=FixLocus.CI,
        scope=RuleScope.BOTH,
        name="UnpinnedActionReference",
        tier=EnforcementTier.BLOCK,
        category="supply-chain",
        autofixable=True,
        orthogonal_gate="skip",
        forces_external_influence=True,
        since="0.2.0",
        rationale=(
            "A mutable tag (@v4) can be silently re-pointed to any commit after review — "
            "including malicious code — with no notification to the consumer. Pinning to a "
            "full commit SHA makes the action content immutable: the code reviewed is the "
            "code that runs. "
            "Customer impact: the CI these actions run builds and publishes the images "
            "deployed into customer tenants — a re-pointed tag is a supply-chain path for "
            "unreviewed code to reach every customer environment, or to exfiltrate the "
            "publishing credentials that sign what customers run."
        ),
        short_description="External GitHub Action not pinned to a full commit digest",
        full_description=(
            "External actions reused via `uses:` must be pinned to a full-length "
            "commit SHA (digest), never a mutable tag (@v4) or branch (@main). A "
            "tag can be re-pointed to malicious code after review. Actions in the "
            "`atlanhq/` org are exempt (they intentionally track @main); local "
            "`./` composite-action refs are exempt (no version to pin)."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/ci.prose.md",
        ),
    ),
    RuleDefinition(
        id="C002",
        canonical_reference=(
            "atlan-metabase-app .github/workflows/ — the full bootstrap-managed set, "
            "resynced by `atlan-application-sdk-conformance bootstrap` rather than "
            "hand-edited. The canonical content is the bootstrap output, so re-running it "
            "is the fix; editing the file in place is what caused the drift."
        ),
        fix_locus=FixLocus.CI,
        scope=RuleScope.APP,
        name="BootstrapWorkflowDrift",
        tier=EnforcementTier.WARN,
        category="ci-consistency",
        autofixable=True,
        orthogonal_gate="skip",
        since="0.3.0",
        rationale=(
            "Managed CI workflows enforce fleet-wide guarantees: uniform security scanning, "
            "consistent release gating, current conformance checks. Drift means an app runs "
            "an older workflow that may lack a recently-added security gate or use a "
            "deprecated step — invisible until exploited or until the step fails."
        ),
        short_description="Managed CI workflow is absent or has drifted from the bootstrap canonical",
        full_description=(
            "The `atlan-application-sdk-conformance bootstrap` command installs a "
            "standard set of CI workflow shims into `.github/workflows/`. This rule "
            "flags any managed file that is missing or whose content has diverged "
            "from what `bootstrap` would write, plus any *retired* shim still "
            "present — one `bootstrap` once installed fleet-wide and now deletes, "
            "which until it does keeps firing on every PR with nothing behind it. "
            "A vendored script that was managed and is now retired (the review "
            "gate's `.github/scripts/connector_review_gate.py`, replaced with its "
            "workflow by `connector-reviewer.yaml`; Release Gate's "
            "`.github/scripts/release_gate.py`, which `release-gate.yaml` now runs "
            "from application-sdk) is reported the same way. "
            "Re-run `bootstrap` to re-sync (the same bare re-run removes a retired "
            "file). The fleet count of a retired shim's findings is also what "
            "allows application-sdk to delete the reusable that shim called: the "
            "reusable stays until the count reaches zero, or every remaining copy "
            "fails at startup. Structural drift is flagged while intentional per-repo value "
            "choices (e.g. `unit_tests_workflow_file`) are preserved. "
            "`conformance-upload-sarif.yaml` is opt-in, for public repos only: "
            "absent is clean, since a private repo cannot accept the upload "
            "without GitHub Advanced Security. A copy without the "
            "`bootstrap --sarif-upload true` marker is reported for removal, which "
            "a bare re-run does. "
            "The exceptions are `tests.yaml` and `renovate.json`, write-if-absent "
            "scaffolds a bare re-run never rewrites — pass `--resync` to pull their "
            "structure forward, which likewise preserves each file's recognized "
            "per-repo values (tests.yaml's app-name, app-image-name, enable-e2e, "
            "services-script, unit-coverage-fail-under, force-external-runtime, "
            "dataforge-hermetic-fallback, dataforge-lifecycle and any explicit `secrets:` mapping; "
            "renovate.json's auto-merge mode).\n\n"
            "A caveat `--resync` cannot express: the canonical template has no slot "
            "for per-repo *rationale*. Values survive, the comments explaining them "
            "do not. That matters where the comment is the only thing protecting a "
            "deliberate choice — a repo pinning `dataforge-hermetic-fallback: "
            '"false"` because it has no seedable source loses the note saying the '
            "reusable's `true` default would fall back to a source that does not "
            "exist and report the e2e leg green. The setting survives; the reason a "
            "reviewer would need before changing it does not (FND-2542).\n\n"
            "`--resync` refuses rather than downgrading. A re-render replaces the "
            "whole file, so anything the canonical template has no place for would "
            "be deleted; when a `tests.yaml` declares such a thing (an extra job "
            "whose name branch protection requires, say), `--resync` leaves the "
            "file untouched and names what it would have lost, and this rule's "
            "finding says the same so the recommended remediation cannot silently "
            "decline. The two values that made this necessary were a "
            "`force-external-runtime: true` (its loss makes the app boot into "
            "`DaprNotDetectedError`) and an explicit `secrets:` mapping silently "
            "downgraded to `secrets: inherit` (which can neither compose nor rename, "
            "so it cannot populate the per-connector `E2E_SOURCE_ENV_JSON` the "
            "integration and e2e tiers read) — both now preserved, and neither "
            "failed anywhere near the resync: CI reddened two tiers later with what "
            "read as a source-system credential error.\n\n"
            "Two recognized values are app-owned opt-*ups*, allowed so an app doing "
            "the better thing does not report as drifted. `tests.yaml`'s "
            "`unit-coverage-fail-under` may raise the app's unit-test coverage floor "
            "above the floor `tests-reusable.yaml` applies by default, on the "
            "scaffold and across `--resync` alike; a value *below* the SDK floor is "
            "still drift (an app may not use its own workflow to duck under a "
            "fleet-wide bar), the finding names the line, and `--resync` removes it "
            "so the app inherits the SDK floor. Whether the resulting floor is high "
            "enough to ever fail a run is T014's question, not this rule's. "
            "`build-and-publish.yaml`'s `use_ghcr_base` may self-select the GHCR "
            "base-image redirect ahead of the SDK-side default flipping; because "
            "that shim IS always-overwrite, `bootstrap` also reads the opt-in back "
            "off the file and re-renders it rather than silently reverting the app "
            "to Harbor. Set it with `--use-ghcr-base` or by hand; pass "
            "`--use-ghcr-base false` to remove it."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.COMMAND,
            target="atlan-application-sdk-conformance bootstrap --json",
            note=(
                "run with no other flags; `--resync` is a human-only remedy for "
                "drifted `tests.yaml` / `renovate.json` (FND-2542)"
            ),
        ),
    ),
    RuleDefinition(
        id="C003",
        canonical_reference=(
            "atlan-openapi-app .gitignore — carries every entry this rule requires, "
            "including `.venv/`, `.atlan/`, `.claude/worktrees/` and `remediation/`. "
            "A missing entry is usually the newest one, added centrally after the "
            "repo was scaffolded."
        ),
        fix_locus=FixLocus.CI,
        scope=RuleScope.BOTH,
        name="GitignoreMissingEntry",
        tier=EnforcementTier.WARN,
        category="ci-consistency",
        # False rather than a per-finding-shape split: this ID covers two
        # cases with different remediability (see full_description) — the
        # absent-file case is mechanically fixed by `bootstrap`, but the
        # far more common missing-entry case is judgment-only and routes to
        # residue. `autofixable` is a single per-rule bool (no schema
        # support for "some findings under this ID are, some aren't"), so
        # it's set to the conservative/majority-case value rather than a
        # value that would overstate what most C003 findings actually get.
        autofixable=True,
        orthogonal_gate="skip",
        since="0.4.0",
        rationale=(
            "A .gitignore that is missing standard entries risks accidentally committing "
            "secrets, virtual environments, build artefacts, or IDE noise — each of which "
            "has caused incidents or review friction. The standard set is the minimal "
            "baseline every app repo should carry."
        ),
        short_description=".gitignore is absent or missing a standard required entry",
        full_description=(
            "The `atlan-application-sdk-conformance bootstrap` command scaffolds a "
            "standard .gitignore when the file is absent. This rule flags any required "
            "entry that is missing from the file. One finding is emitted per missing "
            "entry so each can be triaged or suppressed independently. "
            "Equivalences are respected: `.venv` covers `.venv/`, and "
            "`**/node_modules/**` covers `node_modules/`. "
            "Both absent-file and missing-entry findings are WARN only — the file is "
            "app-editable and must never block CI. "
            "Note on autofixable: only the absent-`.gitignore` case is mechanically "
            "fixed (via the same `bootstrap` re-sync as C002); a missing-entry finding "
            "on an existing `.gitignore` always requires human judgment and is not "
            "autofixed, which is why this rule's `autofixable` is false overall."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/ci.prose.md",
        ),
    ),
    RuleDefinition(
        id="C004",
        canonical_reference=(
            "atlan-openapi-app .github/workflows/checks.yml — a thin caller of "
            "`atlanhq/application-sdk/.github/workflows/checks-reusable.yaml@main`, whose "
            "`setup-deps` step owns the retry, instead of the workflow curling a binary "
            "of its own. No workflow or composite action in the three reference apps "
            "downloads a tool inline."
        ),
        fix_locus=FixLocus.CI,
        scope=RuleScope.BOTH,
        name="UnretriedToolDownload",
        tier=EnforcementTier.WARN,
        category="ci-reliability",
        # Not autofixable: the right remediation differs per site — wrap in
        # with-retry.sh, add curl/wget retry flags, or (best) stop downloading
        # and take the tool from the runner cache. Picking between those is a
        # judgment call, so findings route to residue rather than a mechanical fix.
        autofixable=True,
        orthogonal_gate="skip",
        since="0.18.0",
        rationale=(
            "CI that installs its toolchain at job time takes a live dependency on a "
            "third-party CDN every run, and those CDNs serve 5xx bursts lasting minutes. "
            "A one-shot fetch turns a transient upstream blip into a failed build — and "
            "on a merge-queue-gating job, into an ejected PR that costs a full re-queue. "
            "The remediation is almost always a single flag."
        ),
        short_description="CI downloads a tool over the network with no retry",
        full_description=(
            "Flags a `curl`/`wget` that installs something — it writes the response to "
            "a file or pipes it into a shell or `tar` — and carries no retry, plus "
            "`uv python install`, which fetches a python-build-standalone tarball from "
            "GitHub releases with no retry of its own.\n\n"
            "Recognised as retried: the `with-retry.sh` wrapper (including via a shell "
            "variable holding its path), `curl --retry`, and `wget --tries` / "
            "`--retry-on-http-error`. A `curl --retry` WITHOUT `--retry-all-errors` is "
            "still flagged: plain `--retry` covers transport errors but not an HTTP 503, "
            "which is the failure this rule exists for. Tuning-only companion flags "
            "(`curl --retry-delay` / `--retry-max-time`, `wget --waitretry`) never count "
            "on their own: they pace a retry but do not enable one — "
            "`wget --waitretry=10` without `--tries` still makes exactly one attempt. Flags "
            "are evaluated per command segment (split on `&&` / `||` / `;`; a pipe does "
            "not split), so one curl's complete retry does not excuse a sibling curl's "
            "incomplete one.\n\n"
            "Not flagged: fetches whose body is read rather than installed (a version "
            "lookup, a `-o /dev/null` health probe — those sit in their own poll loops), "
            "and localhost URLs.\n\n"
            "WARN, not BLOCK: existing repos carry these throughout, and a one-shot "
            "fetch is a reliability defect rather than a security or correctness one. "
            "The best fix is often not a retry at all but removing the download — "
            "taking the tool from the runner tool cache, or from "
            "`atlanhq/application-sdk/.github/actions/setup-deps@main`."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/ci.prose.md",
        ),
    ),
    RuleDefinition(
        id="C005",
        canonical_reference=(
            "atlan-openapi-app .pre-commit-config.yaml — ruff and ruff-format, then "
            "pyright, and nothing else that sorts or formats Python. No isort hook, no "
            "isort dev dependency and no isort config table; atlan-mysql-app is the "
            "same. The SDK itself dropped isort the same way (FND-4247)."
        ),
        fix_locus=FixLocus.CI,
        scope=RuleScope.APP,
        name="IsortAlongsideRuff",
        tier=EnforcementTier.BLOCK,
        category="ci-consistency",
        autofixable=True,
        orthogonal_gate="skip",
        since="0.68.0",
        rationale=(
            "Ruff already formats, lints and sorts imports (its `I` rule), so an isort "
            "hook next to it is a second sorter that can disagree with the first: each "
            "rewrites what the other accepted, and the pre-commit run never settles. The "
            "isort hook and the isort in the dev group are also pinned separately, so "
            "`uv run isort` can rewrite files CI accepted (FND-4247). One sorter, pinned "
            "once, is the SDK's own setup and that of the reference apps.\n"
            "Customer impact: the connector's pre-commit and CI lint jobs can fail on "
            "import order that one sorter wrote and the other rejects, which blocks "
            "its release train and a customer's fix from shipping until someone "
            "untangles it by hand."
        ),
        short_description=(
            "isort is configured next to ruff (pre-commit hook, `[tool.isort]` or a "
            "dependency)"
        ),
        full_description=(
            "Flags three signs of isort in an app repo, one finding each: a "
            "`.pre-commit-config.yaml` hook that is isort (a `pycqa/isort` repo, or a "
            "hook with `id: isort`); a `[tool.isort]` table in `pyproject.toml`; and an "
            "`isort` requirement in `pyproject.toml` (`dependencies`, an optional "
            "dependency list or a dependency group).\n\n"
            "The fix removes all three, and the `isort` entries in `uv.lock`, and "
            "leaves ruff as the only sorter. Import order stays enforced only if the "
            "repo selects ruff's `I` rule; the reference apps do not, and this rule "
            "does not require it. A repo that runs isort from its own scripts (a poe "
            "task, a hook, a workflow step) has to move those to `ruff check --select "
            "I --fix` or drop them; this rule does not look for them.\n\n"
            "A repo that must keep isort for a reason (say, a script that calls it) "
            "suppresses the one site with `# conformance: ignore[C005] <why>` on that "
            "line or the line above; the reason is required.\n\n"
            "Scope `app`: the SDK has no use for it (it dropped isort itself). BLOCK: "
            "the fleet sweep (FND-6344) removed isort from every app that had it, so "
            "a finding here is a regression or an app the sweep did not reach."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/ci.prose.md",
        ),
    ),
)
