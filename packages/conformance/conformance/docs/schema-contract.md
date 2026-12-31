# Conformance Schema Contract

> **Version:** v1 · **SARIF version:** 2.1.0 · **Profile version:** `atlan/profileVersion = "v1"`
>
> This document is the authoritative reference for the Atlan fleet conformance
> violation schema (BLDX-1385).  It defines what every consumer (CI, Renovate gate,
> OpenProse remediation loop, dashboards) can rely on.

---

## 1. Design rationale

The conformance suite emits **SARIF 2.1.0** as its wire format rather than a bespoke
schema, for three reasons:

1. **Existing art** — SARIF covers ~90% of requirements (rule catalog, findings-with-locations,
   stable fingerprints, fix suggestions, suppressions, invocation exit codes).  GitHub's code
   scanning tab ingests SARIF natively; Trivy already uploads SARIF in this repo.
2. **Industry-standard vocabulary** — consumers, tooling, and reviewers already understand
   `level`, `suppressions`, `kind`, `fixes`.  No bespoke field needs explaining.
3. **Governance gaps filled in `properties` bags** — the few concepts SARIF lacks (`tier`,
   `mechanism`, `orthogonalGate`, `externalInfluence`) go into optional namespaced `properties`
   entries that are additive-safe and never break the schema.

The vendored **`sarif-schema-2.1.0.json`** (from SchemaStore, OASIS provenance) is the
validation contract.  Every produced document must validate against it via
`suite.schema.validate_sarif()`.

---

## 2. Concept → SARIF mapping

| Conformance concept | SARIF construct | Notes |
|---|---|---|
| **Rule catalog** (rules-as-data) | `run.tool.driver.rules[]` (`reportingDescriptor`) | `id`, `name`, `shortDescription`, `helpUri`, `defaultConfiguration.level` |
| **One detected violation** | `run.results[]` | references rule via `ruleId` + `ruleIndex` |
| **File + line** | `result.locations[].physicalLocation` | `artifactLocation.uri` + `region.{startLine,startColumn,…}` |
| **Stable identity** (dedup / oscillation) | `result.partialFingerprints["atlanConformance/v1"]` | SHA-256[:16] of `ruleId + normalised_uri + startLine` |
| **Enforcement tier** warn/block | `result.level` / rule `defaultConfiguration.level` | `block → "error"`, `warn → "warning"`; `atlan/tier` is the source of truth |
| **Inline justified suppression** | `result.suppressions[].kind = "inSource"` | `justification` = the reason; `location` = annotation site |
| **Central allowlist** (future) | `result.suppressions[].kind = "external"` | reserved; mirrors `.security/base-allowlist.json` style |
| **Explicit pass** | `result.kind = "pass"` | lets a clean rule emit a positive result |
| **Proposed fix** | `result.fixes[]` (`artifactChanges`) | populated by the remediation layer (BLDX-1388) |
| **Rule mechanism** | `properties["atlan/mechanism"]` | `"static"` or `"test"` — lets the loop re-run the narrowest gate |
| **Remediation hint** | `result.properties["atlan/hint"]` | machine-actionable hint for the model |
| **Suite version** | `run.tool.driver.version` | = conformance package release, e.g. `"0.4.0"` |
| **Repo / commit** | `run.versionControlProvenance[]` | `repositoryUri`, `revisionId` (SHA), `branch` |
| **Gate decision** | `run.invocations[0].exitCode` | `0` = gate passed, `1` = gate failed (≥1 failing result, or ≥1 file not analysed) |
| **File not analysed** (e.g. it does not parse) | `run.invocations[0].toolExecutionNotifications[]` | `level: "error"`, `descriptor.id: "conformance/parse-failure"`, location = the file and the line the parser stopped at; also sets `executionSuccessful: false`. `level: "warning"` (non-gating) in a `--rule` run |
| **Disposition totals** | `run.properties["atlan/summary"]` | `{passing, failing, warning, suppressed}` counts |

---

## 3. The three-state disposition (derived, never stored)

Disposition is **computed from native SARIF fields** by `derive_disposition()` — it is not
stored as a separate field in the report.  This keeps the schema clean (no competing enum)
while giving every consumer a single, unambiguous answer.

| Disposition | `result.kind` | effective `level` | `result.suppressions` | Gate effect | Governance signal |
|---|---|---|---|---|---|
| **PASS** | `"pass"` | any | (n/a) | none | clean-fleet count |
| **FAILING** | `"fail"` | `"error"` | empty | **blocks CI** | violating-app count for `block` rules |
| **WARNING** | `"fail"` | `"warning"` | empty | counted, non-blocking | violating-app count for `warn` rules → graduation signal (BLDX-1393) |
| **SUPPRESSED** | `"fail"` | any | non-empty | non-blocking | **own category** → suppression-rate signal |

**Key invariant:** suppression takes precedence over level.  A `block`-tier result with an
`inSource` suppression is **SUPPRESSED**, not FAILING.  This means inline justified suppressions
are always counted in their own category regardless of the rule's enforcement tier.

**Gate derivation:**

```python
exit_code = 1 if any(derive_disposition(r) == Disposition.FAILING for r in results) else 0
```

Results that are SUPPRESSED or WARNING never fail the gate.

---

## 4. `atlan/*` properties reference

### 4.1 Rule properties (`reportingDescriptor.properties`)

| Key | Type | Required | Description |
|---|---|---|---|
| `atlan/tier` | `"warn"` \| `"block"` | yes | Source of truth for enforcement tier |
| `atlan/mechanism` | `"static"` \| `"test"` | yes | Verification mechanism; controls minimum re-check scope |
| `atlan/category` | `string` | yes | Rule family (e.g. `"silent-swallow"`, `"log-format"`) |
| `atlan/autofixable` | `bool` | yes | Whether the remediation layer can produce a mechanical fix |
| `atlan/orthogonalGate` | `string` | no | Gate a fix PR must not edit (e.g. `"tests"`) |
| `atlan/since` | `string` | no | SDK version the rule was introduced |
| `atlan/forcesExternalInfluence` | `bool` | no | Structural, rule-level guarantee that every fix for this rule counts as having used untrusted external content (e.g. C001), independent of the per-result `atlan/externalInfluence` below |
| `atlan/canonicalReference` | `string` | no | The reference-app file that already has the compliant shape (`RuleDefinition.canonical_reference`); present on every app-facing rule so the remediation model knows which of `atlan-mysql-app` / `atlan-metabase-app` / `atlan-openapi-app` to open before fixing. Every cited path and backticked symbol is checked nightly against the apps' `main` (`conformance.tools.verify_canonical_references`) |
| `atlan/remediationReference` | `object` | no | How the fix is performed (`RuleDefinition.remediation_reference`): `{"kind", "target", "note"}`. `kind` is `"prescription"` or `"command"` on an auto-fixable rule, and `"skill"`, `"guide"` or `"decision"` on a migration rule. A `skill` target is a directory under `skills-dir`; a `prescription` or `guide` target is a file path relative to the `conformance` package; a `command` target is the command line; a `decision` target names who decides and `note` states the choice. Present on every app-facing rule |

### 4.2 Result properties (`result.properties`)

| Key | Type | Required | Description |
|---|---|---|---|
| `atlan/hint` | `string` | no | Machine-actionable remediation hint for the model |
| `atlan/externalInfluence` | `bool` | no | Set by the remediation layer if input included untrusted external content; routes to human review (§6.4 of the design doc) |

### 4.3 Run properties (`run.properties`)

| Key | Type | Required | Description |
|---|---|---|---|
| `atlan/profileVersion` | `string` | yes | Always `"v1"` for this profile |
| `atlan/summary` | `object` | no | `{passing, failing, warning, suppressed}` counts for cheap dashboarding |

---

## 5. Rule catalog (`suite/rules/`)

Rules are **typed Python**, not YAML.  Each series module (`ci.py`, `error_handling.py`,
`logging.py`) exposes a `RULES: tuple[RuleDefinition, ...]`; `suite/rules/__init__.py`
combines them into an immutable `CATALOG: Mapping[str, RuleDefinition]` (O(1) lookup).
Each entry maps to a `reportingDescriptor` and carries the `atlan/*` governance fields.
Rule ID namespaces:

| Prefix | Domain |
|---|---|
| `E001–E099` | Error-handling patterns |
| `L001–L099` | Logging patterns |
| `C001–C099` | CI/workflow supply-chain (action-pinning, permissions, trigger hygiene) |
| `T001–T099` | Test-quality patterns (reserved) |
| `D001–D099` | Dependency patterns (pyproject.toml conformance against the SDK contract) |

**A new rule is just a new entry in the appropriate series module** — it automatically fans
out to every consumer app on the next upgrade, and the suite invalidates every app's
conformance verdict on the next reconcile.  No per-app authoring needed (§4.1 of the design doc).

The per-series rule catalogs below are **auto-generated** from the Python source and live in
`conformance/docs/rules/`.  Regenerate with `uv run atlan-application-sdk-conformance gen-rule-docs`;
`tests/test_generate_rule_docs.py` runs `--check` against the committed directory on every
suite-tests leg, so a stale, missing or orphaned file fails CI.

| Prefix | Domain | Catalog |
|---|---|---|
| `E001–E099` | Error-handling patterns | [rules/error-handling.md](rules/error-handling.md) |
| `L001–L099` | Logging patterns | [rules/logging.md](rules/logging.md) |
| `C001–C099` | CI/workflow supply-chain | [rules/ci.md](rules/ci.md) |
| `T001–T099` | Test-quality patterns (reserved) | — |
| `D001–D099` | Dependency patterns | [rules/dependency.md](rules/dependency.md) |

---

---

## 6. Tiering and suppression governance (BLDX-1393)

### 6.1 Tiers

* **`warn`** — visible, counted, non-blocking.  New rules start here to avoid turning the
  fleet red overnight.
* **`block`** — failures fail the gate and block merges.
* There is intentionally **no `off` tier** — a wrong rule is *deleted*, not parked.

### 6.2 Inline justified suppression

At fleet scale, some rule will be legitimately wrong for one location in one app.  The
mechanism is an **inline annotation in the source file** — it lives next to the code, surfaces
in code review, and is counted in the violation report as its own category.

The suppression is a SARIF `result.suppressions[]` entry:

```json
{
  "kind": "inSource",
  "justification": "optional-dep guard: PIL is never available in CI but is fine",
  "location": {
    "physicalLocation": {
      "artifactLocation": {"uri": "src/connector/extractor.py"},
      "region": {"startLine": 87}
    }
  }
}
```

The detector is responsible for discovering these annotations in the source and emitting
suppressed results (not omitting the result entirely).

**No `off` tier + counted suppressions** = the fleet-wide suppression rate for a rule is
the early-warning signal that the rule is wrong, *before* it graduates to `block`.

### 6.3 Data-triggered graduation (`warn → block`)

Promote a rule from `warn` to `block` when:
- Violating-app count is below threshold **and** not growing (a number the suite already
  emits in `atlan/summary.warning`)
- The canary cohort has been clean for the observation window

A wrong rule promoted prematurely is caught by the fast yank path: a rule-tier override
in the catalog does not require an SDK rollback (§6.3 of the design doc).

### 6.4 Config-based tier exemption (`[tool.conformance]`)

Inline suppression (§6.2) assumes the violation has a concrete line to annotate. Some
rules instead check for the **absence** of something repo-wide — no test under
`tests/integration/`, no `tests/e2e/` suite at all — where there is no single offending
line, only a missing one. For those, the canonical exemption surface is a
`[tool.conformance]` table in the repo's own `pyproject.toml`:

```toml
[tool.conformance]
exempt_test_tiers = ["integration", "e2e"]
```

This is a **durable, repo-wide** exemption — it says "this rule does not apply to this
repo at all right now," as opposed to inline suppression's **single-instance, ad hoc**
scope ("this one violation, here, for this reason"). Use `[tool.conformance]` when:

* The rule detects a missing file/directory/suite, so there is no line to suppress on.
* `atlan.yaml` — the file that would otherwise be the natural home for a per-app
  toggle — is generated from the Pkl contract and must not be hand-edited.
* The exemption should survive as long as the underlying condition holds (e.g. "this
  scaffold app has no external source to integrate against yet"), not just until the
  next edit near a specific line.

Prefer inline suppression (§6.2) whenever a concrete line exists — it is more visible in
code review and self-documents at the violation site. Reach for `[tool.conformance]`
only for the repo-wide-absence case above.

Each `[tool.conformance]` key is namespaced per rule family (`exempt_test_tiers` is
T011–T012's key; a future rule needing the same durable-exemption shape should add its
own key here rather than overloading an existing one) and is read directly by the
check module that owns it — there is no central registry, matching how each rule owns
its own inline-suppression parsing. Document the specific keys a rule module reads in
that module's own docstring (see `suite/checks/test_structure.py`) and in its
`docs/rules/*.md` entry; this section is the cross-rule convention reference, not a key
inventory.

### 6.5 Vendored source and code that runs without the SDK

Three exemptions follow from what a repo declares about its source, with nothing to
configure (`suite/ownership.py`):

* **Vendored source.** A finding under a directory named `vendor`, `_vendor`, `vendored`
  or `third_party` that itself holds a non-empty provenance file (`README`, `LICENSE`,
  `NOTICE`, `VENDOR`, `VENDORED` or `UPSTREAM`) is emitted as **SUPPRESSED**, with a
  justification naming the directory.  A fix made in the copy is lost at the next
  re-vendor.  Only rules whose fix rewrites the flagged line are covered
  (`VENDORED_EXEMPT_RULES`); security, runtime-breakage and architecture rules still
  report, and so does a `vendor/` directory with no provenance file.
* **SDK-free packages.** A nested package whose own `pyproject.toml` does not depend on
  `atlan-application-sdk` cannot satisfy a rule whose only fix is an SDK import
  (`SDK_ONLY_RULES`: E012, L002), so those rules do not apply there and emit nothing.
  A package with dynamic dependencies or extras proves nothing and is still checked, and
  a vendored copy inside such a package stays **SUPPRESSED** as above.
* **Databricks notebooks.** The same rules do not apply to a file whose first line is
  `# Databricks notebook source`: it runs on the Databricks cluster, without the SDK.

---

## 7. Evolution rules

This schema is a **versioned interface** between deterministic detection and probabilistic
remediation.  Evolution rules:

1. **Only add optional fields** — never remove or retype a field in a stable release.
2. **New SARIF-native optional fields** (e.g. `rank`, `security-severity`) are non-breaking —
   add them when decided, no schema change needed.
3. **Profile version** (`atlan/profileVersion`) increments on any breaking change to the
   `atlan/*` vocabulary.
4. **Rule IDs are stable** — never reuse a retired ID.  A deleted rule's ID is retired forever.
5. **Fingerprint key suffix** (`atlanConformance/v1`) increments if the hashing scheme changes,
   so old and new fingerprints coexist without false deduplication.
6. **Rule catalog tiers** (`warn`/`block`) may change between SDK minor versions, but the
   change must be accompanied by a catalog note and staged rollout (canary cohort first).

---

## 8. Consumer guide

### CI / Renovate gate

```sh
# Run the full suite; exit code drives the gate.
uv run atlan-application-sdk-conformance detect --repo . --output report.sarif
echo "Exit code: $?"

# Run only the C001 action-pinning check (low-level):
uv run python -m conformance.suite.checks.actions_pinning --root . .github
```

### Files the suite could not analyse

The runner parses every Python file the in-scope checks discovered, once, with
its own interpreter. A file that does not parse is skipped by every check, so
it has no results. It is not clean: the runner records it as an `error`-level
`toolExecutionNotifications` entry, sets `executionSuccessful` to `false`, and
fails the gate. `--exit-zero` softens it like any blocking violation, and
`--exclude` takes the file out of scope altogether.

A `--rule` run is the exception. Its exit code covers exactly the requested
rules, but the parsed files come from every check in their series, and the
runner cannot tell whether a requested rule would ever scan a given file. So in
a `--rule` run the notification is `level: "warning"`, `executionSuccessful`
stays `true`, and the gate is not failed.

On GitHub Actions each failure is annotated on its file, up to seven, plus one
aggregate annotation with the full count. GitHub drops annotations past ten per
level without saying so; the aggregate is the one that always survives.

```python
invocation = report.runs[0].invocations[0]
for note in invocation.tool_execution_notifications or []:
    print(note.locations[0].physical_location.artifact_location.uri, note.message["text"])
```

### Parsing for dashboards

```python
import json
from conformance.suite.schema import derive_disposition, Disposition, SarifReport

report = SarifReport.model_validate(json.loads(open("report.sarif").read()))
for result in report.runs[0].results:
    d = derive_disposition(result)
    # d in {Disposition.PASS, FAILING, WARNING, SUPPRESSED, None}
```

### Reading summary counts (no full parse needed)

```python
summary = report.runs[0].properties.get("atlan/summary", {})
# {"passing": 12, "failing": 0, "warning": 3, "suppressed": 1}
```

### OpenProse remediation loop

The loop consumes `results` where `derive_disposition(r) == Disposition.FAILING` or
`== Disposition.WARNING`.  The `atlan/hint` property provides a machine-actionable starting
point.  The `atlan/mechanism` on the matching rule drives which gate scope to re-run.

---

## 9. Golden example

See `../tests/fixtures/golden_four_dispositions.sarif.json` for a complete, validated
SARIF 2.1.0 document illustrating all four dispositions (PASS, FAILING, WARNING,
SUPPRESSED) against the same source file with two different rules.
