---
id: FP18
applies-to: [app, "lineage-capabilities.yaml"]
---
# A change to what lineage can be built updates the lineage capability sheet

Principle: `lineage-capabilities.yaml` says what lineage the app can build: its raw material, the
systems it links to (`points_to`), the switches that gate it and their defaults. A change that
widens, narrows or gates that lineage changes the sheet in the same pull request.
Why: Other teams and tools read the sheet to answer "can this connector link X to Y, and what must
the customer turn on". A sheet that lags the code promises lineage that is not built, or hides
lineage that is.
Ask:
- Does the diff add, remove or rename a linkable source or target (an allowlist entry, a source-to-connector map, a match type, an edge type or level), and does `points_to`, `within_system` or `raw_material` say the same after the change?
- Does it add a lineage switch or flag, or change the default or what a switch gates, and does `switches` or a `needs` entry match?
- Does a sheet line the diff touched, or one it should have touched, now say something the code does not do?
Don't flag: what the deterministic sheet check reports: a missing or invalid sheet, a stale
`source_hash` or `commit`, a `by: script` fact that no longer reproduces, a changed file under
`watched_paths` with no sheet change. No conformance rule covers whether the sheet's meaning still
matches the code, so that is the question here. Do not flag refactors, renames, logging, tests,
typing, performance or bug fixes that leave the linkable systems, edge types and switch defaults as
they were.
Severity: High when the code now builds lineage the sheet denies, or the sheet claims lineage the
code no longer builds. Medium for a wrong default, `needs` text or match-type list.
