# migrate_v3 — v2 → v3 migration tooling

A toolkit that automates most of the work of migrating a connector from application-sdk v2 to v3.

| Tool | What it does |
|------|-------------|
| `rewrite_imports.py` | Deterministic import-path rewriter (libcst) |
| `run_codemods.py` | Composable codemod pipeline CLI — runs structural codemods A1–A7 in order |
| `check_migration.py` | Static checker — definition of "done" |
| `fingerprint.py` | Connector type classifier (sql_metadata / sql_query / incremental_sql / custom) |
| `extract_context.py` | Structured context extraction & difficulty scoring for AI-assisted migration |
| `MIGRATION_PROMPT.md` | AI agent instructions for structural refactoring |

---

## Recommended workflow

```
1. rewrite_imports          →  handles ~40 import path changes deterministically
1b. run_codemods            →  automated structural codemods (A1–A7): remove decorators,
                                rewrite signatures/returns/handlers, rewrite activity calls,
                                remove activities_cls, rewrite entry point
2. check_migration          →  shows remaining structural work
3. AI / human               →  follows MIGRATION_PROMPT.md to merge classes
3b. directory consolidation →  move app/activities/<name>.py → app/<name>.py, delete v2 dirs
4. check_migration          →  all FAILs should now pass
5. pytest                   →  confirm nothing broke
5b. e2e test generation     →  generate v3 equivalent if BaseTest e2e tests exist
```

---

## Prerequisites

```bash
# libcst must be installed (it is in the dev dependency group, a default
# group, so a plain `uv sync` installs it too)
uv sync --all-extras --all-groups
```

### Connector dependency on application-sdk

`atlan-application-sdk` v3.0.0 is published on PyPI. The connector's
`pyproject.toml` should pin it with a normal version range:

```toml
[project]
dependencies = [
    "atlan-application-sdk>=3.0.0,<4.0.0",
]
```

If the connector was previously using a git source override (common during
v3 development), remove the `[tool.uv.sources]` block — it's no longer
needed and leaving it pins the connector to an unstable ref:

```toml
# DELETE THIS if it exists
[tool.uv.sources]
atlan-application-sdk = { git = "https://github.com/atlanhq/application-sdk", branch = "main" }
```

Then run `uv sync` to resolve against the published release.

---

## Step 1 — Rewrite imports

```bash
# Rewrite a single connector file in-place
python -m tools.migrate_v3.rewrite_imports path/to/connector.py

# Rewrite an entire connector repo directory
python -m tools.migrate_v3.rewrite_imports src/my_connector/

# Preview changes without writing (dry-run)
python -m tools.migrate_v3.rewrite_imports --dry-run src/my_connector/
```

The rewriter:
- Rewrites all deprecated `from application_sdk.<v2> import …` paths.
- Adds `# TODO(upgrade-v3): …` comments above imports that also require
  structural refactoring (class merges, API changes, removed symbols).
- Preserves all formatting, comments, and non-import code exactly.

Imports that the rewriter **cannot** fix automatically (structural work):

| v2 | v3 | Why manual |
|----|----|----|
| `WorkflowInterface` + `ActivitiesInterface` | `App` + `@task` | Classes must be merged |
| `BaseSQLMetadataExtractionWorkflow` + `Activities` | `SqlApp` | Classes must be merged |
| `BaseApplication` | `run_dev_combined()` | Different call pattern |
| `Worker` | `create_worker()` | Registration is automatic now |
| `auto_heartbeater` | built into `@task` | Decorator removed |

---

## Step 1b — Run the structural codemods

```bash
# Preview, then apply
python -m tools.migrate_v3.run_codemods --dry-run src/my_connector/
python -m tools.migrate_v3.run_codemods src/my_connector/
```

Each file is rewritten against the contracts of the v2 template its classes
extend (directly or through a local subclass), so in a metadata + query app the
query activities get the `sql_query` contracts while the rest get
`sql_metadata`. A file with no v2 class, or classes of more than one type,
takes the app-level fingerprint. `--connector-type` overrides the type for
every file. `incremental_sql` uses its own contracts for `fetch_tables`,
`fetch_columns` and `run`, and the `sql_metadata` ones for the rest.

Any `@activity.defn` or `@workflow.run` method with no contract for its
file's type is listed as `UNRESOLVED` (and in `unresolved_methods` in the
`--output-json` report): it keeps its v2 signature, and an activity gets the
default `@task(timeout_seconds=600)`, so migrate it by hand.

---

## Step 2 — Check what remains

```bash
# Check a directory
python -m tools.migrate_v3.check_migration src/my_connector/

# Check a single file
python -m tools.migrate_v3.check_migration src/my_connector/app.py

# No colour (for CI logs)
python -m tools.migrate_v3.check_migration --no-color src/
```

Exit codes:
- `0` — all FAIL checks pass (WARNs may be present)
- `1` — one or more FAIL checks remain
- `2` — usage error

### FAIL checks (block the migration)

| Rule | What it detects |
|------|-----------------|
| `no-deprecated-imports` | Any remaining `from application_sdk.<v2> import …` |
| `no-v2-decorators` | `@workflow.defn`, `@activity.defn`, `@auto_heartbeater` |
| `no-execute-activity-method` | `workflow.execute_activity_method(…)` |
| `no-sync-get-client` | Sync `get_client(` call |
| `handler-typed-signatures` | Handler methods still using `*args`/`**kwargs` instead of typed contracts |
| `no-unbounded-escape-hatch` | `allow_unbounded_fields=True` in connector contracts (SDK-internal only) |
| `no-base-application` | `BaseApplication(` — v2 entry-point class |
| `no-dapr-client` | `DaprClient()` — direct Dapr SDK usage in non-test files |
| `no-temporalio-direct-import` | `from temporalio import workflow/activity` — direct Temporal imports |

### WARN checks (advisory)

| Rule | What it detects |
|------|-----------------|
| `typed-task-signatures` | `Dict[str, Any]` near a `@task` method |
| `app-subclass-missing` | No `App` / template subclass found in the tree |
| `handler-base` | Handler class not using v3 `Handler` base |
| `entry-point` | No `run_dev_combined` or CLI reference found |
| `no-v2-directory-structure` | `app/activities/` or `app/workflows/` directories still present |
| `response-format-change` | `fetch_metadata` / `preflight_check` definitions (response shape changed in v3) |
| `use-app-state` | `self._state` direct access — use `self.context.state_store` instead |

---

## Step 3 — Structural refactoring

Open `MIGRATION_PROMPT.md` and follow the relevant section for your
connector type:

- §2a — SQL metadata extraction
- §2b — SQL query extraction
- §2c — Incremental SQL metadata extraction
- §3  — Custom (non-SQL) connector
- §4  — Handler (always required)
- §5  — Entry point (always required)

Run the checker again after finishing each section to track progress.

---

## Step 4 — Verify

```bash
# Re-run the checker — all FAILs should pass
python -m tools.migrate_v3.check_migration src/my_connector/

# Run the connector's test suite
uv run pytest tests/
```

---

## File layout

```
tools/migrate_v3/
  __init__.py           package marker
  import_mapping.py     single source of truth for all v2→v3 mappings
  contract_mapping.py   method → typed Input/Output model lookup table
  rewrite_imports.py    libcst import rewriter (deterministic)
  run_codemods.py       composable codemod pipeline CLI (runs A1–A7 in order)
  check_migration.py    grep-based validation script (stdlib only; certify runs it with no SDK install)
  fingerprint.py        connector type classifier (sql_metadata / sql_query / etc.)
  extract_context.py    structured context extraction & difficulty scoring
  MIGRATION_PROMPT.md   AI agent instructions for structural refactoring
  README.md             this file
  codemods/             libcst-based structural codemods (A1–A7)
```

---

## Adding a new mapping

If a connector uses a deprecated symbol that is not in the mapping table yet:

1. Open `import_mapping.py`.
2. Add an entry to `SYMBOL_MAP` (for a specific symbol rename) or `MODULE_MAP`
   (for a module-path-only change where the symbol name is unchanged).
3. Re-run the rewriter and checker to confirm the new entry behaves correctly.

A target must not be a deprecated SDK name: `tests/unit/tools/test_import_mapping.py`
fails if one is in `packages/conformance/conformance/data/deprecated_symbols.json`.
The one exception is `SqlQueryExtractor`, which the query-log entries keep
until `SqlApp` has a query-log capability (owner review of #4552); the test
names it and why. The App and handler base-class names the tool matches live
once, in `tools/migrate_v3/__init__.py`; add a new SDK base there.

---

## Retirement

This tool exists for v2 apps. Delete `tools/migrate_v3/`, `tests/unit/tools/`,
and `libcst` from the dev dependency group in one PR once both hold:

1. No consumer imports v2 code: `/audit-consumers`, checking for an import
   from any module under `DEPRECATED_MODULE_ROOTS` in `import_mapping.py`
   (the same match as check_migration's `no-deprecated-imports` rule), finds
   no repo.
2. Certify no longer runs `check_migration` (the "v3 shape" check in
   `docs/standards/app-certification.md`), or a conformance rule has taken
   over what it checks.

v4.0.0 is the deadline either way: it removes `SqlQueryExtractor`, which the
rewriter still targets. Before v4.0.0, either the tool is gone or those
entries point at the replacement.

---

## Caveats

- The rewriter only handles `from X import Y` style imports.
  `import application_sdk.workflows` (bare module imports without `from`) are
  not rewritten — these are uncommon in practice.
- The checker uses pattern matching, not AST analysis.  False positives are
  possible in strings or comments; use `# noqa` or rename the variable if
  needed.
- `Dict[str, Any]` warnings fire only in files that also contain `@task`.
