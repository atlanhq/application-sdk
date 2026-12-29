"""Generate per-series rule catalog documents from the typed Python source.

Usage
-----
Regenerate all docs (normal developer workflow):

    uv run atlan-application-sdk-conformance gen-rule-docs

Check whether committed docs are up-to-date (CI gate):

    uv run atlan-application-sdk-conformance gen-rule-docs --check

Direct invocation:

    python -m conformance.tools.generate_rule_docs
    python -m conformance.tools.generate_rule_docs --check
    python -m conformance.tools.generate_rule_docs --outdir /tmp/rule-docs

Design
------
Each call reads the live Python rule definitions from ``conformance.suite.rules``,
renders one Markdown file per series, and either writes the files or
(with --check) compares them to the committed versions.  The output is
deterministic: same inputs → identical bytes, so ``--check`` is a
reliable staleness gate.
"""

from __future__ import annotations

import argparse
import re
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

from conformance.suite.rules import (
    _ALL_SERIES,
    assert_registry_consistent,
    get_rule,
)
from conformance.suite.schema.catalog import RemediationKind, RuleDefinition
from conformance.suite.schema.disposition import EnforcementTier

# ---------------------------------------------------------------------------
# Per-series metadata (what can't be derived from the RuleDefinition model)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeriesMeta:
    title: str
    """Human-readable title for the series."""
    prefix: str
    """Single-letter series prefix, e.g. ``"E"``."""
    source_module: str
    """Repo-relative path to the Python source, for the header comment."""
    output_filename: str
    """Filename under ``conformance/docs/rules/``."""
    checker: str
    """Short description of the checker that produces findings."""
    suppression_example: str
    """Example suppression directive for the series."""
    stability_note: str | None = None
    """Optional series-level prose rendered above the rule table (e.g. the
    rule-id stability contract).  RST double-backticks are converted to
    Markdown.  ``None`` renders nothing."""


# Rule-id stability contract — kept verbatim in sync with the module docstrings
# of rules/prescriptions.py and rules/optimizations.py so the policy is visible
# to consumers reading the rule catalog, not only to code readers.
_ID_STABILITY_NOTE = (
    "**Rule-id stability (non-migration policy):** rule ids are a "
    "permanent public contract — each is exposed in the SARIF ``help_uri`` and "
    "referenced by inline ``# conformance: ignore[...]`` suppressions across the "
    "fleet.  An id therefore **never migrates and never changes**, even if a "
    "future domain series (S/B/T/A/…) later subsumes the same topic.  When a "
    "domain series takes over an area, the rule is retired in place (kept "
    "documented, no longer firing) and the new rule gets a fresh id — the "
    "original id is never reused or reassigned."
)


# Not every rule about exceptions is an E-series rule, and the split is not
# obvious from either series title.  The E-series grades the handling code
# itself and needs nothing but the AST; the error-seam rules grade *which class*
# an app couples to and need the SDK's published error surface as input data, so
# they sit with the other seam rules in the P-series.  Someone opening
# error-handling.md to find "the error rules" would otherwise never learn the
# error-seam rules exist.
_E_SERIES_SEAM_CROSSREF = (
    "**See also — error-seam rules live in the P-series:** the E-series grades "
    "*how* an app handles an exception, decidable from the AST alone, and most of "
    "it applies to the SDK and consumer apps alike.  Rules about *which* error "
    "class an app is allowed to couple to — ``P043`` "
    "``NonPublicErrorControlFlow`` and ``P045`` ``PrivateErrorClassImport`` — are "
    "seam rules: they grade a consumer app against "
    "``application_sdk.errors.__all__``, the SDK's published error contract, and "
    "so are app-scoped and require that surface as input data.  They are "
    "documented alongside the orchestration, storage and client seam rules in "
    "[prescriptions.md](prescriptions.md#p043)."
)


_SERIES_META: list[SeriesMeta] = [
    SeriesMeta(
        title="Error-Handling Rules (E-series)",
        prefix="E",
        source_module="conformance/suite/rules/error_handling.py",
        output_filename="error-handling.md",
        checker="`suite.checks.error_handling` (AST-based)",
        suppression_example="# conformance: ignore[E012] intentional: stdlib interop",
        stability_note=_E_SERIES_SEAM_CROSSREF,
    ),
    SeriesMeta(
        title="Logging Rules (L-series)",
        prefix="L",
        source_module="conformance/suite/rules/logging.py",
        output_filename="logging.md",
        checker="`suite.checks.logging` (AST-based)",
        suppression_example="# conformance: ignore[L001] intentional: dynamic message",
    ),
    SeriesMeta(
        title="CI/Workflow Supply-Chain Rules (C-series)",
        prefix="C",
        source_module="conformance/suite/rules/ci.py",
        output_filename="ci.md",
        checker=("`suite.checks.actions_pinning` and related workflow checks (static)"),
        suppression_example="# conformance: ignore[C001] intentional: org-internal action",
    ),
    SeriesMeta(
        title="Dependency Rules (D-series)",
        prefix="D",
        source_module="conformance/suite/rules/dependency.py",
        output_filename="dependency.md",
        checker="`suite.checks.dependency_conformance` (TOML-based, static)",
        suppression_example=(
            "# conformance: ignore[D002] intentional: pinned to pre-release for hotfix"
        ),
    ),
    SeriesMeta(
        title="Prescription Rules (P-series)",
        prefix="P",
        source_module=(
            "conformance/suite/rules/prescriptions.py, "
            "conformance/suite/rules/orchestration.py, "
            "conformance/suite/rules/storage.py, "
            "conformance/suite/rules/entrypoint_alignment.py, "
            "conformance/suite/rules/entrypoint.py, "
            "conformance/suite/rules/client_seam.py, "
            "conformance/suite/rules/client_lifecycle.py, "
            "conformance/suite/rules/credential_seam.py, "
            "conformance/suite/rules/error_seam.py, "
            "conformance/suite/rules/determinism.py, "
            "conformance/suite/rules/app_name_alignment.py, "
            "conformance/suite/rules/transform_templates.py, "
            "conformance/suite/rules/portability.py, "
            "conformance/suite/rules/atomic_publish.py, "
            "conformance/suite/rules/retry_ladder.py, "
            "conformance/suite/rules/run_scratch.py"
        ),
        output_filename="prescriptions.md",
        checker=(
            "`suite.checks.prescriptions` (P001–P003, P008–P015, P044, P059, P070; "
            "P068 gated on the app's locked SDK), "
            "`suite.checks.orchestration` (P004–P007, scans test files too), "
            "`suite.checks.entrypoint_alignment` (P016), "
            "`suite.checks.entrypoint` (P017–P018, scans test files too), "
            "`suite.checks.client_seam` (P019), "
            "`suite.checks.httpx_proxy` (P066), "
            "`suite.checks.error_seam` (P043/P045, scans test files too), "
            "`suite.checks.determinism` (P020–P024, P031, P036, P054, P069), "
            "`suite.checks.app_identity` (P074, folding in P025, K009, K013 and O005), "
            "`suite.checks.sdr` (P029/P030, P037/P038/P039, P042, P051, P075), "
            "`suite.checks.transform_templates` (P040, scans template YAML), "
            "`suite.checks.text_io_encoding` (P046), "
            "`suite.checks.atomic_publish` (P050), "
            "`suite.checks.retry_ladder` (P060), "
            "`suite.checks.fetch_failure_wiring` (P076), "
            "`suite.checks.credential_seam` (P053, gated on the app's locked SDK), "
            "`suite.checks.client_lifecycle` (P056/P057, gated on the app's locked SDK), "
            "`suite.checks.offload_cancel` (P064/P065, gated on the app's locked SDK), "
            "`suite.checks.run_scratch` (P067, gated on the app's locked SDK) "
            "(all AST-based / cross-artifact)"
        ),
        suppression_example="# conformance: ignore[P001] intentional: generic cleanup payload",
        stability_note=_ID_STABILITY_NOTE,
    ),
    SeriesMeta(
        title="Preflight-Gate Rules (F-series)",
        prefix="F",
        source_module="conformance/suite/rules/preflight.py",
        output_filename="preflight.md",
        checker=(
            "`suite.checks.preflight` (cross-file AST over the preflight handler, "
            "its helpers and the entrypoint contracts; F016 also reads the scenario "
            "registrations under `tests/unit/`). "
            "No rule executes tests: F016 checks the scenario matrix is defined, "
            "and the test gate checks it passes."
        ),
        suppression_example=(
            "# conformance: ignore[F005] intentional: progress log, not a failure"
        ),
        stability_note=(
            _ID_STABILITY_NOTE
            + " F001–F005 were published as P032–P035 and P047 and moved to this "
            "series in PR #3710 before any fleet suppression referenced them; the "
            "vacated P-ids are retired and never reused. F017–F018 were retired "
            "in 0.39.0 and deleted in 0.40.0; their ids are never reused."
        ),
    ),
    SeriesMeta(
        title="Optimisation / Recommendation Rules (O-series)",
        prefix="O",
        source_module="conformance/suite/rules/optimizations.py",
        output_filename="optimizations.md",
        checker="`suite.checks.optimizations` (AST-based)",
        suppression_example="# conformance: ignore[O001] intentional: stdlib json required here",
        stability_note=_ID_STABILITY_NOTE,
    ),
    SeriesMeta(
        title="Test-Quality Rules (T-series)",
        prefix="T",
        source_module="conformance/suite/rules/tests.py",
        output_filename="tests.md",
        checker=(
            "`suite.checks.integration_marking` (T001), "
            "`suite.checks.sdr_test_checks` (T002-T003), "
            "`suite.checks.dev_entrypoint` (T004), "
            "`suite.checks.test_quality` (T005-T009), "
            "`suite.checks.test_structure` (T010-T013), "
            "`suite.checks.coverage_config` (T014-T015), "
            "`suite.checks.e2e_deployment_name` (T016), "
            "`suite.checks.e2e_agent_spec` (T017), "
            "`suite.checks.integration_deselect` (T018), "
            "`suite.checks.asyncio_loop_scope` (T019), "
            "`suite.checks.e2e_workflow_shape` (T020-T022), "
            "`suite.checks.e2e_generated_harness` (T023-T024), "
            "`suite.checks.entrypoint_e2e_coverage` (T025), and "
            "`suite.checks.e2e_system_app_base` (T026) (AST/TOML/YAML-based)"
        ),
        suppression_example=(
            "# conformance: ignore[T001] intentional: marked dynamically via add_marker"
        ),
    ),
    SeriesMeta(
        title="Container Image Conformance Rules (I-series)",
        prefix="I",
        source_module="conformance/suite/rules/dockerfile.py",
        output_filename="dockerfile.md",
        checker="`suite.checks.dockerfile_conformance` (Dockerfile static analysis)",
        suppression_example=(
            "# conformance: ignore[I001] SDK builds the base image, not consuming it"
        ),
    ),
    SeriesMeta(
        title="Backwards-Compatibility / Deprecation Rules (B-series)",
        prefix="B",
        source_module="conformance/suite/rules/deprecation.py",
        output_filename="deprecation.md",
        checker="`suite.checks.deprecation` (AST-based)",
        suppression_example=(
            "# conformance: ignore[B001] intentional: migration deferred to next sprint"
        ),
        stability_note=_ID_STABILITY_NOTE,
    ),
    SeriesMeta(
        title="Security / Secret-Hygiene Rules (S-series)",
        prefix="S",
        source_module="conformance/suite/rules/security.py",
        output_filename="security.md",
        checker="`suite.checks.security` (AST-based)",
        suppression_example=(
            "# conformance: ignore[S002] intentional: platform self-auth, no SDK seam"
        ),
        stability_note=_ID_STABILITY_NOTE,
    ),
    SeriesMeta(
        title="Contract-Toolkit Conformance Rules (K-series)",
        prefix="K",
        source_module="conformance/suite/rules/contract_toolkit.py",
        output_filename="contract-toolkit.md",
        checker=(
            "`suite.checks.legacy_contract` (K001–K002, pkl-source regex, scans "
            "``contract/**/*.pkl`` and every directory whose ``PklProject`` "
            "depends on the toolkit), "
            "`suite.checks.generated_freshness` (K003–K005, scans "
            "``contract/PklProject``, ``contract/PklProject.deps.json``, "
            "``atlan.yaml``, ``app.yaml``, and ``app/generated/**``), "
            "`suite.checks.manifest_contract` (K006/K015, cross-references "
            "``app/generated/**/manifest.json`` against Python ``Output`` contracts "
            "and the SDK ``App``'s ``legacy_workflow_types`` declaration)"
        ),
        suppression_example=(
            "// conformance: ignore[K001] intentional: phased migration tracked in BLDX-XXXX"
        ),
    ),
]


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------

_AUTOGEN_BANNER = """\
<!-- AUTO-GENERATED — do not edit this file directly.
     Source of truth: {source_module}
     To regenerate:  uv run atlan-application-sdk-conformance gen-rule-docs
     To check CI staleness: uv run atlan-application-sdk-conformance gen-rule-docs --check -->
"""


def _rst_to_md(text: str) -> str:
    """Convert RST-style double-backtick literals to Markdown single-backtick code spans."""
    return re.sub(r"``([^`]+)``", r"`\1`", text)


_CODE_BLOCK_DIRECTIVE_RE = re.compile(r"^\.\.\s+code-block::\s*(\S*)")

_DEFAULT_CODE_BLOCK_LANG = "python"


def _split_literal_blocks(text: str) -> list[tuple[str, bool, str]]:
    """Split RST-ish *text* into ``(chunk, is_code, lang)`` segments.

    A literal block is opened either by a ``.. code-block:: <lang>`` directive
    or by a line ending in ``::`` (the RST "expository text::" convention), and
    extends through every immediately-following blank or indented line, ending
    at the first non-indented, non-blank line (or EOF).  Blank lines bordering
    the block are trimmed.  Everything else is prose.

    ``lang`` is the language named by an explicit ``.. code-block:: <lang>``
    directive, or ``_DEFAULT_CODE_BLOCK_LANG`` for the bare ``::`` convention
    (which carries no language of its own). ``lang`` is ``""`` for prose
    segments (``is_code`` is ``False``).

    This exists because a naive "split on blank lines, then ``textwrap.fill``
    every paragraph" pass (the previous behaviour) reflows literal blocks
    exactly like prose — collapsing every code example in the rule docs onto
    one run-on line (see BLDX-1520).  Callers must render ``is_code``
    chunks verbatim (dedented, inside a fenced block) and leave everything
    else to the existing paragraph-fill logic.
    """
    lines = text.split("\n")
    segments: list[tuple[str, bool, str]] = []
    prose_buf: list[str] = []

    def flush_prose() -> None:
        if not prose_buf:
            return
        para = "\n".join(prose_buf)
        if para.strip():
            segments.append((para, False, ""))
        prose_buf.clear()

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.rstrip()
        directive_match = _CODE_BLOCK_DIRECTIVE_RE.match(stripped)
        opens_block = directive_match or (stripped.endswith("::") and stripped != "::")
        if not opens_block:
            prose_buf.append(line)
            i += 1
            continue

        j = i + 1
        block_lines: list[str] = []
        while j < n and (lines[j].strip() == "" or lines[j].startswith((" ", "\t"))):
            block_lines.append(lines[j])
            j += 1
        while block_lines and block_lines[0].strip() == "":
            block_lines.pop(0)
        while block_lines and block_lines[-1].strip() == "":
            block_lines.pop()

        if not block_lines:
            # Nothing indented followed — not actually a literal block intro.
            prose_buf.append(line)
            i += 1
            continue

        # A bare "::"-ending line becomes ":" in the surrounding prose; a
        # ".. code-block::" directive line is dropped entirely (the fenced
        # block below replaces it).
        if not directive_match:
            prose_buf.append(stripped[:-1])
        flush_prose()
        lang = directive_match.group(1) if directive_match else ""
        segments.append(
            (
                textwrap.dedent("\n".join(block_lines)),
                True,
                lang or _DEFAULT_CODE_BLOCK_LANG,
            )
        )
        i = j

    flush_prose()
    return segments


_LIST_ITEM_RE = re.compile(r"^(?:[-*]|\d+\.)\s")


def _fill_paragraph(para: str) -> str:
    """Rewrap one prose paragraph to 88 chars, keeping list items apart.

    A paragraph whose lines start ``- ``, ``* `` or ``1. `` is a list: each
    item (its marker line plus the indented continuation lines under it) is
    filled on its own with a two-space hanging indent.  Filling the whole
    paragraph at once would join every item into one Markdown paragraph.
    """
    groups: list[list[str]] = []
    for line in para.split("\n"):
        if _LIST_ITEM_RE.match(line) or not groups:
            groups.append([line])
        else:
            groups[-1].append(line)
    filled: list[str] = []
    for group in groups:
        if _LIST_ITEM_RE.match(group[0]):
            filled.append(
                textwrap.fill(
                    " ".join(part.strip() for part in group),
                    width=88,
                    break_long_words=False,
                    break_on_hyphens=False,
                    subsequent_indent="  ",
                )
            )
        else:
            filled.append(
                textwrap.fill(
                    "\n".join(group),
                    width=88,
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )
    return "\n".join(filled)


def _tier_badge(tier: EnforcementTier) -> str:
    return f"`{tier.value}`"


def _bool_icon(value: bool) -> str:
    return "yes" if value else "—"


def _rule_anchor(rule: RuleDefinition) -> str:
    return rule.id.lower()


_PACKAGE_BLOB = "https://github.com/atlanhq/application-sdk/blob/main/packages/conformance/conformance/"

_REMEDIATION_LABEL = {
    RemediationKind.PRESCRIPTION: "Fix by",
    RemediationKind.COMMAND: "Fix by",
    RemediationKind.SKILL: "Migrate with",
    RemediationKind.GUIDE: "Migrate with",
    RemediationKind.DECISION: "Decision",
}


def _remediation_line(rule: RuleDefinition) -> tuple[str, str]:
    ref = rule.remediation_reference
    if ref is None:
        return ("Fix by", "")
    if ref.kind is RemediationKind.SKILL:
        value = f"the ``{ref.target}`` skill (``skills-dir``)"
    elif ref.kind is RemediationKind.DECISION:
        value = f"{ref.target} decides"
    elif ref.kind is RemediationKind.COMMAND:
        value = f"``{ref.target}``"
    else:
        value = f"[`{ref.target}`]({_PACKAGE_BLOB}{ref.target})"
    if ref.note:
        value = f"{value} — {ref.note}"
    return (_REMEDIATION_LABEL[ref.kind], value)


def _render_rule_block(rule: RuleDefinition) -> list[str]:
    """One rule's full documentation block (shared by the per-series doc and
    the per-rule file, so the two can never drift)."""
    lines: list[str] = []
    anchor = _rule_anchor(rule)
    since = rule.since or "—"
    autofixable = _bool_icon(rule.autofixable)

    lines.append(f"## {rule.id} — `{rule.name}` {{#{anchor}}}")
    lines.append("")

    # Metadata row.  ``fix_locus`` is exception-only — unset means "the source
    # of the repo under scan", which ``Scope`` already said — so the segment is
    # omitted rather than printed as a default.  Printing it every time is what
    # made it stop being read.
    metadata = [
        f"**Tier:** {_tier_badge(rule.tier)}",
        f"**Scope:** `{rule.scope.value}`",
    ]
    if rule.fix_locus is not None:
        metadata.append(f"**Fix belongs in:** `{rule.fix_locus.value}`")
    metadata.extend(
        [
            f"**Category:** `{rule.category}`",
            f"**Autofixable:** {autofixable}",
            f"**Since:** {since}",
        ]
    )
    lines.append(" · ".join(metadata))
    lines.append("")

    # Short description as a blockquote
    if rule.short_description:
        lines.append(f"> {_rst_to_md(rule.short_description)}")
        lines.append("")

    # Rationale — why the rule exists
    if rule.rationale:
        rationale_text = _rst_to_md(rule.rationale)
        wrapped = textwrap.fill(
            rationale_text, width=88, break_long_words=False, break_on_hyphens=False
        )
        lines.append(f"**Rationale:** {wrapped}")
        lines.append("")

    # Canonical reference / interactions / terminal state — the "what do I
    # actually do about this" block.  Deliberately ABOVE the full description:
    # it answers where the fix belongs and what "already correct" looks like,
    # which is what a reader needs before the mechanics of the check.
    remediation = _remediation_line(rule)
    if (
        rule.canonical_reference
        or rule.rule_interactions
        or rule.terminal_state
        or remediation[1]
    ):
        lines.append("### What correct looks like")
        lines.append("")
        for label, value in (
            ("Compliant example", rule.canonical_reference),
            remediation,
            ("Interacts with", rule.rule_interactions),
            ("Already correct when", rule.terminal_state),
        ):
            if not value:
                continue
            wrapped = textwrap.fill(
                _rst_to_md(value),
                width=88,
                break_long_words=False,
                break_on_hyphens=False,
                initial_indent="",
                subsequent_indent="  ",
            )
            lines.append(f"- **{label}:** {wrapped}")
        lines.append("")

    # Full description — convert RST backticks, preserve paragraph breaks,
    # and render literal blocks verbatim as fenced code (not reflowed).
    if rule.full_description:
        desc = _rst_to_md(rule.full_description.strip())
        for chunk, is_code, lang in _split_literal_blocks(desc):
            if is_code:
                lines.append(f"```{lang}\n{chunk}\n```")
                lines.append("")
                continue
            # Rewrap each prose paragraph individually to 88 chars for clean diff
            for para in re.split(r"\n{2,}", chunk):
                lines.append(_fill_paragraph(para))
                lines.append("")

    return lines


# The rule id inside a suppression directive, e.g. the "E012" in
# "# conformance: ignore[E012] intentional: stdlib interop".
_SUPPRESSION_ID_RE = re.compile(r"^(.*?ignore\s*\[)[^\]]*\]")

# Rules of a ``//``-directive series (K) whose findings anchor only on Python
# source, where a ``//`` directive is a SyntaxError: their by-id example uses
# ``#``.  A rule that anchors on both pkl and Python keeps the series form.
_PYTHON_ANCHORED_RULES: frozenset[str] = frozenset({"K032"})

# Rules whose findings anchor on generated JSON, which holds no comment: their
# directive lives in the contract (``contract/*.pkl``, ``//`` syntax) and covers
# every finding of the rule in the app, not one line.
_CONTRACT_SUPPRESSED_RULES: frozenset[str] = frozenset({"P075"})

# Rules whose checker ignores directives, so a page must not offer one.
_UNSUPPRESSIBLE_RULES: frozenset[str] = frozenset({"K036"})


def _rule_suppression_example(meta: SeriesMeta, rule: RuleDefinition) -> str:
    """The series' suppression directive, re-pointed at exactly ``rule``.

    A by-id file is the *only* thing a one-rule consumer reads, so the directive
    it prints has to name that rule — printing the series example (a different
    id) leaves the actual finding live when copied.  The comment syntax is taken
    from the series example rather than hardcoded, because it is not uniform
    across series (K-series directives are ``//``, not ``#``).  The rationale is
    a placeholder: justification text is mandatory for a directive to take
    effect, and the series example's reason does not apply to this rule.
    """
    m = _SUPPRESSION_ID_RE.match(meta.suppression_example)
    if m is None:  # pragma: no cover — every series example carries an id
        raise ValueError(
            f"series {meta.prefix} suppression_example has no ignore[...] id: "
            f"{meta.suppression_example!r}"
        )
    prefix = m.group(1)
    if rule.id in _PYTHON_ANCHORED_RULES:
        prefix = re.sub(r"^//", "#", prefix)
    if rule.id in _CONTRACT_SUPPRESSED_RULES:
        prefix = re.sub(r"^#", "//", prefix)
    return f"{prefix}{rule.id}] intentional: <why this is deliberate here>"


def _successor(rule: RuleDefinition) -> tuple[RuleDefinition, SeriesMeta] | None:
    """The rule that took *rule* over, with its series, or ``None``.

    Only a rule-ID ``superseded_by`` counts; an ``sdk>=`` marker leaves the rule
    reporting on apps pinned below that version.
    """
    target = rule.superseded_by
    if target is None or target.startswith("sdk>="):
        return None
    meta = next(m for m in _SERIES_META if m.prefix == target[0])
    return get_rule(target), meta


def _render_rule_file(meta: SeriesMeta, rule: RuleDefinition) -> str:
    """A standalone single-rule document (``by-id/<RULE>.md``).

    Exists for context-squeezing consumers — remediation agents and tooling
    that need exactly one rule's guidance should not have to fetch (or be
    prompted with) a whole series document. Same generated-file contract as
    the series docs: deterministic bytes, covered by ``--check``.
    """
    lines: list[str] = []
    lines.append(_AUTOGEN_BANNER.format(source_module=meta.source_module))
    lines.append(f"# {rule.id} · {meta.title}")
    lines.append("")
    lines.append(
        f"Single-rule view — the full series catalog lives at "
        f"[`{meta.output_filename}`](../{meta.output_filename}#{_rule_anchor(rule)})."
    )
    lines.append("")
    successor = _successor(rule)
    if successor is None and rule.id in _UNSUPPRESSIBLE_RULES:
        lines.append(
            f"This rule cannot be suppressed: `ignore[{rule.id}]` has no effect."
        )
    elif successor is None and rule.id in _CONTRACT_SUPPRESSED_RULES:
        lines.append(
            "Findings anchor on generated JSON, which holds no comment. Suppress a "
            "deliberate exception with a line of its own in any `contract/*.pkl`; it "
            f"covers every {rule.id} finding of the app:"
        )
        lines.append("")
        lines.append(f"```pkl\n{_rule_suppression_example(meta, rule)}\n```")
    elif successor is None:
        lines.append(
            "Suppress a finding on the violating line or the line directly above it:"
        )
        lines.append("")
        lines.append(f"```python\n{_rule_suppression_example(meta, rule)}\n```")
    else:
        # A rule another rule took over reports nothing, so a directive naming
        # it suppresses nothing. Print the successor's directive instead.
        successor_rule, successor_meta = successor
        lines.append(
            f"Superseded by [{successor_rule.id}]({successor_rule.id}.md): "
            f"{rule.id} reports nothing, and `ignore[{rule.id}]` suppresses "
            f"nothing. Suppress the {successor_rule.id} finding instead, on the "
            "line its message names or the line directly above it:"
        )
        lines.append("")
        lines.append(
            "```python\n"
            f"{_rule_suppression_example(successor_meta, successor_rule)}\n```"
        )
    lines.append("")
    lines.extend(_render_rule_block(rule))
    while lines and lines[-1] == "":
        lines.pop()
    lines.append("")
    return "\n".join(lines)


def _render_series(meta: SeriesMeta, rules: list[RuleDefinition]) -> str:
    """Return the full Markdown content for one rule series."""
    lines: list[str] = []

    # Header comment
    lines.append(_AUTOGEN_BANNER.format(source_module=meta.source_module))

    # Title
    lines.append(f"# {meta.title}")
    lines.append("")

    # Summary line
    count = len(rules)
    noun = "rule" if count == 1 else "rules"
    lines.append(f"**{count} {noun}** · Checker: {meta.checker}")
    lines.append("")
    lines.append(
        "Suppress a finding on the violating line or the line directly above it:"
    )
    lines.append("")
    lines.append(f"```python\n{meta.suppression_example}\n```")
    lines.append("")

    # Optional series-level prose (e.g. the rule-id stability contract).
    if meta.stability_note:
        wrapped = textwrap.fill(
            _rst_to_md(meta.stability_note),
            width=88,
            break_long_words=False,
            break_on_hyphens=False,
        )
        lines.append(wrapped)
        lines.append("")

    # Summary table
    lines.append("| ID | Name | Tier | Scope | Category | Autofixable | Since |")
    lines.append("|---|---|---|---|---|---|---|")
    for rule in rules:
        anchor = _rule_anchor(rule)
        since = rule.since or "—"
        lines.append(
            f"| [{rule.id}](#{anchor}) | `{rule.name}` | {_tier_badge(rule.tier)}"
            f" | `{rule.scope.value}` | `{rule.category}`"
            f" | {_bool_icon(rule.autofixable)} | {since} |"
        )
    lines.append("")
    lines.append("---")
    lines.append("")

    # Per-rule sections
    for rule in rules:
        lines.extend(_render_rule_block(rule))
        lines.append("---")
        lines.append("")

    # Remove trailing blank line before EOF
    while lines and lines[-1] == "":
        lines.pop()
    lines.append("")  # single trailing newline

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Build per-series rule lists from the ALL_SERIES tuple
# ---------------------------------------------------------------------------


def _group_by_prefix(
    all_series: tuple[tuple[RuleDefinition, ...], ...],
) -> dict[str, list[RuleDefinition]]:
    """Group all rules by their series prefix letter (first char of ID)."""
    grouped: dict[str, list[RuleDefinition]] = {}
    for series in all_series:
        for rule in series:
            prefix = rule.id[0]
            grouped.setdefault(prefix, []).append(rule)
    # Sort each group by numeric part of the ID
    for prefix in grouped:
        grouped[prefix].sort(key=lambda r: int(r.id[1:]))
    return grouped


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate per-series rule catalog Markdown from Python source.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--outdir",
        type=Path,
        default=Path(__file__).parent.parent / "docs" / "rules",
        help="Directory to write generated Markdown files (default: conformance/docs/rules/)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Verify committed files match generated output. "
            "Exits 1 if any file is stale, missing, or an orphaned by-id file "
            "left behind by a rule id that has left the catalog."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    outdir: Path = args.outdir
    check_mode: bool = args.check

    if not check_mode:
        outdir.mkdir(parents=True, exist_ok=True)

    grouped = _group_by_prefix(_ALL_SERIES)

    # Invariant: the doc-metadata table must describe exactly the rule series in
    # the catalog (orphan SeriesMeta → empty doc; undocumented series → silent
    # gap).  Shared with the runner via assert_registry_consistent.
    assert_registry_consistent(meta_series=frozenset(m.prefix for m in _SERIES_META))

    stale: list[str] = []
    by_id = outdir / "by-id"
    expected_by_id: set[str] = set()

    for meta in _SERIES_META:
        rules = grouped.get(meta.prefix, [])
        if not rules:
            continue

        content = _render_series(meta, rules)
        target = outdir / meta.output_filename

        if check_mode:
            if not target.exists():
                print(f"MISSING: {target}", file=sys.stderr)
                stale.append(str(target))
            else:
                on_disk = target.read_text(encoding="utf-8")
                if on_disk != content:
                    print(f"STALE: {target}", file=sys.stderr)
                    stale.append(str(target))
        else:
            target.write_text(content, encoding="utf-8")
            print(f"Wrote {target}")

        # Per-rule files: by-id/<RULE>.md — the context-squeezed single-rule
        # view, generated from the same blocks so it can never drift from the
        # series doc.
        if not check_mode:
            by_id.mkdir(parents=True, exist_ok=True)
        for rule in rules:
            expected_by_id.add(rule.id)
            rule_content = _render_rule_file(meta, rule)
            rule_target = by_id / f"{rule.id}.md"
            if check_mode:
                if not rule_target.exists():
                    print(f"MISSING: {rule_target}", file=sys.stderr)
                    stale.append(str(rule_target))
                elif rule_target.read_text(encoding="utf-8") != rule_content:
                    print(f"STALE: {rule_target}", file=sys.stderr)
                    stale.append(str(rule_target))
            else:
                rule_target.write_text(rule_content, encoding="utf-8")

    # Orphan sweep.  The expected-file loop above can only ever see ids that are
    # still in the catalog, so a by-id file left behind by a deleted id would
    # stay committed and keep being served to one-rule consumers forever.
    if by_id.is_dir():
        for orphan in sorted(
            p for p in by_id.glob("*.md") if p.stem not in expected_by_id
        ):
            if check_mode:
                print(f"ORPHAN: {orphan}", file=sys.stderr)
                stale.append(str(orphan))
            else:
                orphan.unlink()
                print(f"Removed {orphan}")

    if check_mode:
        if stale:
            print(
                f"\n{len(stale)} file(s) are stale, missing or orphaned. "
                "Run `uv run atlan-application-sdk-conformance gen-rule-docs` to update.",
                file=sys.stderr,
            )
            sys.exit(1)
        else:
            print("All rule catalog docs are up-to-date.")


if __name__ == "__main__":
    main()
