# Lineage capability sheet — schema v0 (lab draft)

One file per connector app, at the repo root: `lineage-capabilities.yaml`.
It answers: what raw material does this source expose for lineage, what setup does that need,
which asset types get linked, and which OTHER systems can this app link to.

Every leaf fact carries provenance:
- `by: script` — extracted deterministically from code (a list, a dict, a default, a manifest). Same output every run.
- `by: ai` — a model read prose-like logic and wrote it. Must carry `cite`.
- `cite: "<repo>@<sha> <path>:<start>-<end>"` — required on every fact.

```yaml
schema: lineage-capabilities/v0
app: atlan-powerbi-app
commit: 20cf3ce                    # sha the sheet was generated/checked at
source_hash: <sha256>              # hash of the lineage-relevant files (see `watched_paths`); stale if it changes
watched_paths: [app/lineage/**]    # files whose change must update this sheet

raw_material:                      # kinds: native | definitions | query_log | pushed_events | none
  - kind: definitions
    what: "Power BI table M expressions from the scanner API"
    needs: [{text: "...", default: "off", by: ai, cite: "..."}]
    by: ai
    cite: "..."

within_system:                     # edges whose both ends are this system's own types
  - {from: [PowerBITable], to: [PowerBIDataset], level: table|column, via: crawler|miner, by: script|ai, cite: "..."}

points_to:                         # cross-system: OTHER systems this app links to (app is downstream / does the linking)
  snowflake: {level: column, via: ARS|own|openlineage|keifu, needs_crawled: true, match_types: [Table, View], by: script, cite: "..."}
  odbc:      {supported: false, why: "not in _M_FUNCTION_TO_CONNECTOR", by: script, cite: "..."}

linked_from: []                    # systems known to link INTO this one (filled by the joiner, not by the app)

switches:                          # config flags that gate lineage
  - {name: enable-view-lineage, default: true, gates: "view lineage", by: script, cite: "..."}

catalogued_not_in_lineage: [{type: PowerBIApp, by: ai, cite: "..."}]

unknowns: ["things the generator could not decide; never guess"]
```

Rules:
- Never guess. If unsure, put it in `unknowns`.
- `by: script` facts must be reproducible by running `extractors/<app>.py <repo-path>`.
