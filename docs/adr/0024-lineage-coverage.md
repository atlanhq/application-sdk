# ADR-0024: Lineage Coverage, a Verdict and a Reason for Every Asset

## Status
**Proposed.** Builds on the draft in application-sdk#2204 and replaces it. Direction agreed with
#2204's author and the AppErrors author (2026-11-18): the SDK ships generic reasons and
sub-reasons, apps extend either, and this lands as a new PR that closes #2204.

## Context

When a BI asset has no lineage, support finds out why by reading run artifacts by hand. There's
no fleet-wide view of how much lineage is missing, where it was lost, or whether a customer can fix
it.

#2204 drafted an SDK tracker for this. A Tableau proof of concept then ran the idea inside the app
end to end: one row per asset per run with a verdict, a gap and a reason, written to the tenant's
lakehouse. On a replayed 1.02M-asset run, lineage output was identical and the lineage step went
from 140 s / 481 MiB to 164 s / 586 MiB.

The next step is to make it reusable so connectors report coverage the same way. The scope today is
apps whose Processes output their own assets (BI apps): the reader takes every Process output to be
an entity in the same output files. An app whose Processes output assets it does not write (a table
in another connection) sets `outputs_have_entities=False` on its spec; nothing else here has been
tried on such an app. This ADR takes the AppErrors model (ADR-0013): the SDK owns closed categories and generic reasons, and apps
subclass them.

## Decision

### Taxonomy

| | Owned by | Set |
| --- | --- | --- |
| `ReasonCategory` | SDK, closed | The 12 from #2204. The only reason-derived value allowed as a metric label. |
| `GapCategory` | SDK, closed | `SOURCE` (the source gave too little), `PROCESSING` (the app couldn't build it), `ASSET_RESOLUTION` (the lookup couldn't match a ref) |
| `Verdict` | SDK, closed | `VALID`, `INVALID` (partial or possibly wrong), `MISSING`, `VALID_NONE` (none expected), `PENDING` (waiting on the lookup) |
| Generic reasons | SDK | One `LineageReason` per `ReasonCategory` (`ParserFailure`, `LookupMiss`, and so on) |
| Sub-reasons | SDK | 20 connector-agnostic refinements of a generic reason. 12 for source lineage: custom SQL parse failures, non-SQL source, generic connection type, upstream not in Atlan, upstream under a type the ref didn't request, and others. 8 for BI-internal lineage (see below) |
| App reasons | App | Subclasses of a generic reason or a sub-reason, each with its own `code` |

A reason is a class with ClassVars: `code`, `category`, `gap`, `expected`, `description` and
`customer_message`. It is never instantiated. A subclass inherits `category`, `gap` and `expected`,
and may override them. For example, a null qualifiedName on a column edge is `MISSING_METADATA`
but its gap is `PROCESSING`, because it's an app bug. Every class must declare its own `code`, and
the check runs at class creation. An app can restate an SDK reason under the same code by
subclassing it, to give it the app's own customer wording. Its category can't change. The Tableau
port needed this for 5 codes. `ReasonRegistry` maps a code string back to its class, for rows
read back and for call sites that still pass strings. An unknown code resolves to
`UNINSTRUMENTED_PATH`, with one warning per code, so a typo is never counted as covered.

BI-internal lineage (dataset to report to page, view to explore to tile to dashboard, and their
fields) fails the same few ways in every BI app, so its sub-reasons were designed from three apps
at once: Tableau's existing codes, Power BI's uninstrumented report and page stages, and Looker,
which records nothing for lineage today.

| Sub-reason | Under | Verdict | Tableau | Power BI | Looker |
| --- | --- | --- | --- | --- | --- |
| `BI_UPSTREAM_NOT_EXTRACTED` | `ASSET_NOT_FOUND` | MISSING | 7 codes (dashboard's worksheet or datasource not found) | upstream dataset not crawled | a look or tile whose explore isn't in the run |
| `BI_UPSTREAM_EXCLUDED_BY_FILTER` | `CONNECTOR_LIMITATION` | VALID_NONE | project filters | workspace filters | project include filter |
| `LINEAGE_DISABLED_BY_SETTING` | `CONNECTOR_LIMITATION` | VALID_NONE | 2 flag codes | admin-only mode | no git credentials turns field lineage off |
| `BI_DEFINITION_UNAVAILABLE` | `MISSING_METADATA` | MISSING | | report definition not returned | LookML project not cloned |
| `BI_REFERENCE_UNRESOLVED` | `PROCESS_MAPPING_FAILURE` | MISSING | source field not found | field not in the model | explore field's view not matched |
| `BI_REFERENCE_AMBIGUOUS` | `PROCESS_MAPPING_FAILURE` | INVALID, no funnel bucket | | | several views match the field's view name |
| `TEMPLATED_SQL_UNRESOLVED` | `UNSUPPORTED_SOURCE_FEATURE` | MISSING | | | Liquid in a derived table |
| `EDGE_BUILD_FAILED` | `PROCESS_MAPPING_FAILURE` | MISSING | | report-definition step raised | explore with several parent explores |

`BI_REFERENCE_UNRESOLVED` and `BI_REFERENCE_AMBIGUOUS` are processing gaps: the app holds the whole
extract, so a name it can't resolve, or resolves several ways, is its own matching until shown
otherwise. An ambiguous pick that differs between runs is how lineage flips run to run; the row
names it on every run, whichever asset was picked.

### Verdicts

`assess(status, reason)` gives the app-side verdict. Then `settle(assessment, outcomes)` folds in
the lookup's per-ref outcomes. They follow JoeStar, the resolver every lookup goes through: `HIT`
(with a candidate count), or a miss as `NOT_FOUND`, `FILTERED` or `NO_MATCHING_CONNECTION`. An
asset stays `PENDING` until every ref has an outcome.

`settle` and `RefOutcome` are in the private module `_lookup` for now. Nothing calls them: neither
lookup reports an outcome per ref, and how it will is the lookup owners' design. The table below
is the proposed rule, not a released one.

| Ref outcomes | Settled verdict |
| --- | --- |
| All matched | `VALID`, or `INVALID` if the app already had a partial failure |
| Some missed (`NOT_FOUND` or `NO_MATCHING_CONNECTION`) | `INVALID` / `UPSTREAM_NOT_IN_ATLAN` |
| None matched | `MISSING` / `UPSTREAM_NOT_IN_ATLAN`; `INVALID` if the asset has lineage besides its refs (`otherLineage` on the row) |
| Every miss is `FILTERED`: in Atlan, but under a type the ref didn't request (`matchTypeNames`) or outside the lookup's scope | `INVALID` or `MISSING` / `UPSTREAM_FILTERED`, gap `PROCESSING`: the fix is how the app asks, not a crawl |
| Matched, but at least one hit had several candidates (the lookup picked one) | `VALID`, with `ambiguousRefCount` on the row. A miss or an app-side partial failure on the same asset still decides the verdict |
| A ref the app marked as not expected to resolve (`NOT_EXPECTED`, e.g. a file source) | Ignored; all of them: `VALID_NONE` |

The coverage rate is `VALID / (VALID + INVALID + MISSING)`. `PENDING` and `VALID_NONE` stay out of
the denominator.

`NOT_EXPECTED` matters in practice: on one tenant's replay, 63% of the refs the lookup couldn't
match were file sources or refs the app should never have emitted, so without it a lookup miss
mostly measures app noise.

### Ref outcomes from the lookup (stage 2)

The lookup reports one row per ref; the app's rows join it on `(processQualifiedName,
componentsHash)`:

| Field | Meaning |
| --- | --- |
| `processQualifiedName`, `componentsHash` | Join key (identity v2) |
| `outcome` | `HIT`, `NOT_FOUND`, `FILTERED` or `NO_MATCHING_CONNECTION` (JoeStar's hit and `MissReason`) |
| `candidateCount` | Catalog candidates the ref matched; more than 1 on a hit means the lookup picked one |
| `resolvedQualifiedName`, `connector` | What the lookup picked |

Publish already computes the outcome per ref (its edge resolve keeps the best candidate per ref and
leaves unmatched refs with no resolved name); it doesn't export it, and the candidate count is lost
when it keeps the best. The shared resolver being built for lineage lookups returns a hit with its
candidates or a miss with a reason, and plans to export failures as rows by connector and reason.
That export is the natural source for this table; the SDK only defines the shape and `settle`.

### Funnel buckets

The funnel code is in the private module `_funnel` for now: the mapping below has been checked
against few closed tickets. Rows carry `funnelBucket`; its values are provisional until the
mapping is calibrated.

`funnel_bucket(assessment)` gives a verdict its stage in the support `lineage-funnel` (one label per
closed lineage ticket), so run-time counts can be compared with closed tickets. The SDK owns the
stage as a closed set of stable codes (`FunnelBucket`); the label text a team shows for a code is
the reader's, so a renamed label needs no SDK release and never rewrites stored rows.
`Assessment.to_row()` writes the code as `funnelBucket`, so a reader never re-derives it and a
reason's override shows. The bucket comes
from the reason category; a reason can override it. `VALID` and `PENDING` have none; `VALID_NONE`
is a product expectation; a lookup miss that left other upstreams in place has none, because the
funnel's lookup bucket means no source table resolved.

| Category | `funnelBucket` | Support's label today |
| --- | --- | --- |
| `PARSER_FAILURE` | `PARSE_ERROR` | Parse error |
| `ASSET_NOT_FOUND` | `NOT_EXTRACTED` | Assets and query history not extracted |
| `LOOKUP_MISS` (nothing resolved) | `LOOKUP_ALL_SOURCES` | Failure to lookup all source tables |
| `MISSING_METADATA`, `NO_UPSTREAM_DATA`, `UNSUPPORTED_SOURCE_FEATURE`, `NO_SEARCHABLE_DIALECT` | `SOURCE_SPECIFIC` | Source-specific lineage derivation |
| `PROCESS_MAPPING_FAILURE` | `PROCESS_NOT_CREATED` | Lineage process not created |
| `CONNECTOR_LIMITATION`, and every `VALID_NONE` | `EXPECTATION_MISMATCH` | Product expectation mismatch |
| a reason's own override | `PARTIAL_PARSE`, `NOT_PUBLISHED` | Dataflow too complex for parser; Not processed by Publish App |
| `RELATIONSHIP_FALLBACK`, `OBSERVABILITY_DISABLED`, `UNINSTRUMENTED_PATH` | none | |

The funnel has no bucket for a partial lookup miss or a wrong pick among several candidates. Its
SQL-only buckets (temporary-table chain, outdated DDL, not delivered to QI, target-table lookup)
don't arise for BI apps.

### Ref identity v2

The emitting app and the lookup both hash the ref's `arsIdentity.components`. The hashed fields are
`connectorType|databaseName|schemaName|tableName|name`, where `name` falls back to `columnName`.
That fallback mirrors publish's `COALESCE(name, columnName)` (`app/lib/partitioning/resolve/edges.py`).
v1 hashed `columnName` but not `name`, so every table ref in a schema got the same hash.

Publish has the raw `components_json` at the point it resolves edges. It can compute the same hash
there and join on `(processQualifiedName, componentsHash)`. Not on the input's position: on real
runs the app's ref order and the Process's input order differ for multi-input Processes, so a
positional join pairs the wrong refs. Keifu can compute the same function, but it resolves its own
ETL refs, not the refs a BI app emits.

`matchTypeNames` is not in the hash. Two refs to the same name that request different types share a
hash, so the join can be many-to-many: a consumer that needs one outcome per ref also compares
`matchTypeNames`, which every ref row carries.

### Where the output goes

| What | Where | Why |
| --- | --- | --- |
| Per-asset and per-ref rows | The tenant's store: run artifacts, and the app's own `apps.<app>` lakehouse namespace when the app declares `lakehouse: true` | Rows carry asset names; they stay in the tenant |
| Run totals | One `Lineage coverage outcome` log row: counts per verdict as scalars, gap and category counts as one JSON string. Keys are allowlisted in `logger_adaptor`. | Lands in ClickHouse like the asset-validation outcome row (ADR-0020). An app can't add allowlisted keys itself, so this belongs in the SDK. |

Reason codes never go to logs or metrics, only to the per-asset rows. `Assessment.to_row()` gives
each row `verdict`, `reasonCode`, `reasonCategory`, `gapCategory`, `expectedBasis`,
`customerMessage` and `funnelBucket`; the app adds the asset's identity, including the display name
a customer would use (the first consumer couldn't find assets without it). The run totals event and
two ClickHouse queries are in `docs/concepts/monitoring.md`.

### Shared machinery: what the SDK runs and what an app adds

The first version of this spike left the tracker, the writer and the error handling in each app.
Three apps then had three trackers (Tableau 3,300 lines of coverage code, Looker 1,600), which
does not scale to the long tail. The SDK now owns all of it:

| Piece | What it does |
| --- | --- |
| `CoverageRecorder` | The only coverage code that runs inside an app's lineage step. `missing(key, reason)`: this path built nothing, and why (ignored for the verdict if the output shows lineage after all). `partial(...)`: lineage was built but is incomplete or may be wrong. `unusable(...)`: a Process was written that the app knows can't resolve. `note(...)` for dimensions. `field_missing(...)` counts field misses per parent; a parent that would otherwise stay `PENDING` with no `partial` of its own takes its most frequent field reason (not one that expects no lineage, not an undeclared code; a tie goes to the first recorded) and is `INVALID`. A parent the output shows `VALID` keeps its verdict. `save` / `load` carry it to a later step. |
| `guarded`, `CoverageGuard` | Every recorder method is guarded: the first error stops recording, warns once and is swallowed. A call with an unusable reason is the exception: it is skipped and counted, and recording carries on. Only `Exception` is caught. `save` and `load` never raise either; a recorder file that can't be read gives an empty recorder with its error set. |
| `read_run_output` | Reads the NDJSON the app already wrote for publish: entities (`typeName`, `attributes.qualifiedName`) and `Process` / `BIProcess` / `ColumnProcess` (the spec can name others) with `arsIdentity` inputs. Gives the asset list, which assets have lineage, the lookup refs with their hash, and field counts per parent. Two streaming passes. |
| `run_coverage_step` | Output plus recorder in, asset rows, ref rows and a summary out. Never raises: the summary's `coverageStatus` is `OK`, `DEGRADED` (rows written but known incomplete; `recorderError` and `warnings` say why: the recorder stopped early, skipped calls or left an unreadable file, a Process names an output no entity file contains, a line could not be parsed or is not a record, the app's `refine` hook raised or returned something that is not an assessment, a reason for an asset was recorded under a key that matches no asset in the output, or a code was recorded as a string that no reason class declares) or `FAILED`. The step logs the run's count row itself, with that status, for every outcome. |

An app declares a `CoverageSpec` as data: which asset types should have lineage (a Process that
outputs the asset, and nothing else: see "Lineage kinds" below), which types are
fields and how a field names its parent, which connector types the lookup can resolve, and the key
its recorder calls use. It writes recorder calls where its lineage code skips or fails, and its own
reason subclasses. Nothing registers assets: the asset list is never built inside lineage code.

Why read the output instead of tracking inline (the #2204 tracker):

* The asset pass can't fail or change lineage, because it runs after the lineage step and only
  reads files. An inline tracker puts a call in every asset path of every app, and each of those
  calls then has to be proven harmless.
* An app with no recorder calls still gets a row per asset: has lineage, waits on the lookup, or
  has none (`UNINSTRUMENTED_PATH`). That is the baseline for a fleet rollout.
* Memory grows with failures, not assets.

What it costs: coverage runs after the app's transform, in its own step; the app's output must be
readable by that step; and what only the lineage code knows (why a path was skipped) still needs a recorder
call.

Where an app already has a tracker of its own with call sites in lineage code, as Tableau does, a
small adapter gives the recorder that tracker's method names, and the lineage file changes by one
line.

### The SDK runs the step (Option 1)

Everything around the classifier is the SDK's too, so an app writes three
things: a spec, its reasons where its lineage code makes a decision, and one
call.

| Piece | What it does |
|---|---|
| `App.lineage_coverage` | The app's `CoverageSpec`, a class attribute beside `asset_validation_rules`. `None` (the default): no coverage. `app_name` may be left out; the task fills in the app's name. `RESOLVABLE_CONNECTORS` and `GENERIC_CONNECTORS` (`connectors.py`) are the lists to pass as `sql_connectors` and `generic_connectors`. |
| `coverage.missing` / `partial` / `unusable` / `note` / `field_missing` | The recorder's methods with no recorder passed in: they reach the current activity's recorder through a context variable. With coverage off, or outside an activity, each returns at once. None raises. |
| `coverage.asset(key)` | Names the asset the calls inside the block are about, so a helper deep in the stack can record. An exception that leaves the block is recorded as a partial failure (`EDGE_BUILD_FAILED`) and raised again, unchanged. |
| `coverage.missing_for_type(type, reason)` | Said once: every asset of the type with no Process, and nothing flagged unusable, has no lineage for this reason (a setting that turns the type's lineage off). It replaces the commonest use of `refine`. |
| `coverage.bound(fn)`, `coverage.collect()`, `export()`, `merge()` | For code the context variable does not reach: a bare thread (`bound`), and a process pool (the child records under `collect` and returns `export()`; the parent calls `merge`). `merge` also takes a recorder the app filled explicitly. |
| `LineageCoverageInterceptor` | Registered when `APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE` is on. For an activity of an app that declares `lineage_coverage` (found from the activity type `<app name>:<task>`; any other activity runs untouched), opens a recorder and saves it as `<run prefix>/lineage-coverage/parts/<activity id>.json`, an empty one if nothing was recorded; a retry overwrites its own part. In workflow code it counts the app's activities and puts the count on the coverage step's input (`expected_parts`), so a lost part reads DEGRADED (`RECORDER_PARTS_MISSING`). It compares counts, not activity ids: an extra part can hide a lost one. Unset (flag off on the workflow's worker, or a run older than the count), nothing is checked. The save is bounded by what the attempt has left and swallows every error; a cancel during the save is consumed, so the activity's own result, error or cancel stands. |
| `App.run_lineage_coverage(LineageCoverageInput)` | The one call, from `run()`, after the last upload. It never raises, whatever happens to the activity (a timeout, a lost worker). No spec: `SKIPPED`, and no activity is scheduled. The activity is guarded by `workflow.patched("lineage-coverage-step")`, so a run recorded before the call replays with `SKIPPED`. |
| `App.lineage_coverage_step` (the activity) | Downloads the whole output prefix into a fresh folder and every part; merges the parts in activity start order; classifies in a child process with a timeout; writes the three files beside the output; logs the count row; calls `App.store_lineage_coverage`; uploads. One attempt. |
| `App.store_lineage_coverage` | Hook for the app's queryable store (MDLH). Called for every outcome, `FAILED` included, so the store can hold the gap. When the task could not make its folder, `coverage_dir` is `None` and the hook builds the run's row from `summary`. Its outcome is the result's `store_status`; it never costs the files. The SDK ships no lakehouse writer: it has no Iceberg dependency. |
| `ReasonRegistry.for_package` | Reason classes list themselves by package when they are defined, so an app builds no registry. A code declared twice is left out and named in `clashes`, not raised. |
| `testing`, `report` | `capture_coverage`, `check_run`, `assert_coverage_never_changes_output`, `assert_reasons_are_consistent`; `python -m application_sdk.observability.lineage.report <dir>`. |

Kept from the first cut, on purpose:

- An explicit recorder still works. An app whose lineage code already takes a
  tracker object hands it a recorder and calls `coverage.merge(recorder)` at
  the end of the activity. Nothing in its lineage code changes.
- `refine` stays, as `refine_lineage_coverage` on the app class. One rule
  can't move to a call site: a rule that reads the asset's own attributes and
  overrides whichever reason was recorded first.
- The kernel modules keep their names. Making them private is a rename to do
  with the first app's move, before any app imports them from a release.

Tested by moving the Tableau app onto it: its committed goldens (asset rows, ref
rows, Process files, three fixtures) are unchanged, and the old and new paths
give the same asset and ref rows on a real extract and on sixteen broken
variants of it.

## Changes from #2204

| #2204 | Here | Why |
| --- | --- | --- |
| The SDK ships no reason codes | The SDK ships generic reasons and sub-reasons | The same parse failure in two apps should count as one reason |
| String codes in a dict registry | Reason classes; the registry is built from them | Same as AppErrors; duplicate and malformed codes fail at import |
| Misses only | Every asset gets a row (the Tableau POC rolls fields up into their parent) | The denominator lives in the same table as the misses |
| ARS-dependent assets left out of the denominator | `PENDING` is its own verdict, outside the rate until settled | It's visible, and doesn't drag the rate either way |
| Identity hash v1 | v2, adding `name` | Table refs hashed the same within a schema |

#2204's inline tracker is replaced by the recorder and the output reader above; its writer by
`run_coverage_step`. Its interceptor and context aren't needed: the recorder is passed in by the
app, and the coverage step runs on its own.

## What the spike tested

The Tableau app was ported onto this module on a test branch. Its reasons became subclasses, its
classifier calls `assess`, and it emits the outcome row. It was then compared with the in-app build
on real runs: an internal tenant (replayed and live), a 1.02M-asset run and six more tenants' latest
runs, all read-only.

| Check | Result |
| --- | --- |
| Rows and lineage output, in-app vs SDK | Identical in all 11 comparisons: asset rows, ref rows and Process files |
| Classifier branches reached by real data | 8 of 10; built-but-partial and inherited-at-row-level only in unit tests |
| Ref hash | Equal to the stored hash on 377 of 377 refs |
| `settle` vs a query-side settle | Same verdict on 51 of 51 pending assets, including 10 seeded cases with known answers. Both sides are our rules, so this is agreement, not a test against publish |
| The settle rule vs publish's own lookup | Publish's edge resolve replayed locally on two tenants' runs and caches, read-only: same outcome on 6,843 of 6,845 and 4,041 of 4,041 refs. Publish's picks match the live graph on 2,645 of 2,696 and 878 of 878 refs |
| A ticket with an engineer-confirmed cause | The pre-fix rows flagged every datasource the fix later recovered (27 of 27, nothing else), including 7 failures that logged no warning; publish's lookup then matched the 2 of 4 tables the engineer predicted |
| Outcome row | Lands in ClickHouse once per run, with the allowlisted keys; 3 days of scheduled runs |
| Time and memory at 1M assets | Within run-to-run noise of the in-app build |
| Tableau on the shared machinery | The released lineage file plus one line. On three fixtures, a stored internal run and a replayed 1M-asset run (65 files, 634,759 records), lineage is byte-identical across the unmodified build, coverage off and coverage on. Every hook the lineage step calls was called with bad arguments and with failing internals: none raises |
| The same build live on an internal tenant | Three runs, the largest reading 19,386 entities. Rows appended to the tenant's lakehouse and read back. Against the unmodified release replayed on the same extract: the same 25,390 records with equal attributes; record order and one Process's input order differ, and the unmodified build shows the same variation with the hash seed and the listing order of the extract's files |
| Reader cost at 1M assets | 16 s and 231 MiB in its own process, against 100 s and about 430 MiB for the lineage step it follows |
| Looker and Power BI through the shared machinery | Looker: 48 of 48 fixture rows equal the app-side build on verdict and reason. Power BI: no change to its lineage code; its existing outcome records are read after the run (1,917 of 1,917 recorded keys land on a row over its corpus) |

A second app was mapped the same way (atlan-powerbi-app branch `owen/lineage-coverage-sdk`, tag
`lineage-coverage/pbi-spike-1`). Power BI's 26 outcome codes became subclasses of the SDK's
reasons; over its golden corpus (2,199 recorded outcomes, 6 codes) and a live run (1 more code),
every outcome maps to an SDK category and its verdict agrees with Power BI's own. One gap: Power
BI counts expected skips but records no code for them, so those assets can't carry a reason yet.
Its PowerQuery parser's own 19 failure codes were then mapped too, each by the parser's own
definition: on one stored run, 637 of 718 recorded failures had no reason before and all do now.

**Calibration against closed tickets.** Lineage tickets are closed with an engineer-set funnel
label. Six closed BI tickets were scored with a rule written before scoring (the asset's row from
the last run before the ticket, no judgment after the row is found): one match (seen before the
rule, so not blind), one mismatch and four with no row. The mismatch was a ref whose table exists
in Atlan under a type the ref didn't request; a two-step lookup check named that cause, which led
to the type-filter case of `UPSTREAM_FILTERED`. The four with no row are Power BI report, page and visual-field
lineage, which records no outcome at all. Six is too few for a rate. What it showed is that the
gaps are reach, not wrong verdicts: where an app records nothing for a stage, coverage has nothing
to say. So each app's rollout starts with an instrumentation map (stage, what is recorded, which
codes, which SDK reason, which branches are silent).

**A first consumer.** A support script reads the rows for a ticket (run artifacts or the
lakehouse tables) and states the verdict, reason, owning stage and next step. Writing it changed
the row: `funnelBucket` is now written rather than re-derived; refs into warehouse system schemas
(`INFORMATION_SCHEMA`, `pg_catalog`, `sys`) are marked `NOT_EXPECTED` like file sources, since
Atlan never catalogs them and the miss otherwise reads as "crawl that source"; and rows need the
asset's display name.

Two things the tests changed in this design. Lookup outcomes join on `componentsHash`, because ref
positions differ from Process input order and even between two runs of the same build. And an app
can restate an SDK reason under its code to keep its own wording (5 Tableau codes needed it).

## Options Considered

* **A P003-style code prefix (`<CATEGORY>_<SPECIFIC>`)**. Rejected: every row already carries
  `reasonCategory` and `gapCategory`, so the prefix adds nothing and would rename every existing
  code. A conformance rule that checks app reasons subclass an SDK leaf is still worth having.
* **Writing rows through system-workflows**, as preflight results do. Not possible today. The
  `continuous-preflight/check-results` route writes one hard-coded `preflight_check_results` table
  in its own namespace and accepts no table or schema from the caller.
* **An SDK lakehouse writer.** Deferred. pyiceberg would be a new SDK dependency. The Tableau POC's
  writer stays in the app until a second app needs one.

### Lineage kinds

Lineage is a Process. Every row says which kind its lineage is (`lineageKind`):

| Kind | What it is | Example |
|---|---|---|
| `RELATIONSHIP` | The inputs that link the asset are assets of the output's own connection (a ref that can never resolve, such as a file, does not link it) | a datasource feeding a worksheet |
| `CROSS_SOURCE` | At least one input is outside the connection: a resolvable lookup ref, or an asset named under another connection | a warehouse table feeding a datasource |

The comparison is by connection, not by source type: a Process between two connections of the
same tool is `CROSS_SOURCE`. `crossSourceInputCount` counts concrete inputs only; refs are in
`refCount`.

A relationship between two entities with no Process (a worksheet's workbook, a table's schema) is
hierarchy. It is not lineage and is not read. An earlier version let a spec count such an
attribute as lineage; on a real run every asset wrongly reported as having lineage came from that
rule, so it was removed.

For an asset with no lineage the kind can't be read from inputs, so the row takes the kind its
`AssetRule` declares (`expected_kind`), or none. The summary counts verdicts per kind (`byKind`)
and gives a rate per kind (`totals.coverageRateByKind`), and the run event carries the same counts
in its summary JSON. One rate over both kinds hides the gap that matters: on the first app's
internal run every `VALID` asset was relationship lineage, and every cross-source asset was
`PENDING`, `MISSING` or expected to have none.

## Decided in review

* The SDK ships generic reasons and sub-reasons, and apps extend either (reverses #2204's rule).
* A new PR replaces #2204 rather than folding into its branch.
* An asset with an input that names an asset outright has lineage whatever its refs can do. Refs
  decide the verdict only when every input is a ref: a resolvable ref keeps the asset `PENDING`,
  and refs that can't resolve leave it as the output shows it.
* A Process with no inputs is not lineage. Nor is one whose inputs name nothing: an input counts
  only if it names an asset (a qualifiedName, written bare, under `uniqueAttributes` or under
  `attributes`, or a guid) or carries a lookup ref. The same holds for a `ColumnProcess`. The row
  carries the count as `concreteInputCount`.
* A relationship with no Process is not lineage (see "Lineage kinds").
* A Process an app writes from a container to its children because the customer asked for it (the
  first app's include-workbook-lineage setting: workbook to worksheet) counts as lineage, like any
  other Process. The customer chose to see it in the graph. A child whose own lineage failed then
  reads `VALID`; the failure stays on the row (`failedAttempts`), and the run row records the
  setting so a reader can tell such runs apart.
* A `PENDING` asset that has lineage besides its refs says so on its row (`otherLineage`), so a
  settler working from rows can apply the same rule as `settle`: when every ref misses it is
  `INVALID`, not `MISSING`, and when every ref was not expected to resolve it is `VALID`, not
  `VALID_NONE`.
* `PENDING` has no gap category. Nothing has failed until the lookup reports, so a query on a gap
  never counts an asset that is only waiting.
* Once settled, the app's own partial-failure reason is always in `appReasonCode`, whether or not
  the lookup's outcome took the reason slot. Nothing settles rows yet (`settle` is private), so the
  key is null until the lookup reports.
* A recorder call with an unusable reason is skipped and counted, and the run is `DEGRADED`. Any
  other recorder error still stops recording for the rest of the run.
* A ref the lookup matched to several candidates is lineage, not a gap: the asset is `VALID` and the
  row counts the picks (`ambiguousRefCount`). The evidence: on one tenant 775 refs had 2 candidates,
  the same tables crawled through two connections, and neither the extract nor the catalog records
  enough to call the pick wrong. Counting them `INVALID` would report a duplicate crawl as broken
  lineage. What still holds from that data: a lookup that changes its tie rule moves those edges,
  and the count is how a reader finds them. (An app-side ambiguous match, `BI_REFERENCE_AMBIGUOUS`,
  stays `INVALID`: the app holds the whole extract and chose among its own names.)
* `CACHE_MISS` is renamed `LOOKUP_MISS` (category, generic reason and code) before its first
  release: under ARS there is no cache, and the name can't change after release without a
  deprecation cycle.
* The funnel stage stays in the SDK as stable codes (`FunnelBucket`), so every app's rows carry it
  with no app code; the label text for each code is owned by whoever reads the rows. The eight
  label constants and the category map are no longer public names.
* The three decisions above that rest on the lookup or on ticket calibration (an ambiguous pick as
  `VALID`, the `settle` rule, the funnel stages) are held in private modules (`_lookup`,
  `_funnel`) rather than released as public names, so they can change when the lookup's owners
  and the calibration data say so. The public names are what an app needs to report stage 1: the
  recorder, the spec and reader, the coverage step, and the reasons.

## Open questions

1. Restating an SDK reason by subclassing it under the same code: the right shape, or should
   customer wording live outside the reason class?
2. A field that inherits its parent's verdict gets the parent's gap but keeps its own code. Decided
   for the Tableau port: its category also comes from the parent's reason, so category and gap
   name the same stage; the code stays its own and the row records `inheritedFrom`.
3. Rolling fields up into their parent keeps field column refs only as counts, so stage 2 can't
   settle them per field. For now fields settle from their parent's outcome: the parent is the
   unit people act on. Per-field settle (keeping the refs, at a memory cost) can come later.
4. A whole phase failing (Power BI's report-definition step catches one exception for all of it)
   used to surface as `UNINSTRUMENTED_PATH`. Each asset in it can now carry `EDGE_BUILD_FAILED`.
   Is a run-level flag also needed?

## Not in this spike

The lookup-side outcome export (proven feasible by the local replay, not built), and an SDK
lakehouse writer (Tableau's stays in the app). The Tableau port onto the shared machinery lives on
an app branch; Looker and Power BI were run through it by script and are not ported yet. The rollout
skill (`adopt-lineage-coverage`, modelled on `typed-failures`) is not in this PR: its draft described
the first version, so it comes back written from the second app's port.
