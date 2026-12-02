"""The review engine lens and connector-reviewer share (FND-5640).

Empty for now. The engine both reviewers run (diff parsing, the index, triage,
file selection, bundling, the context builders, the approach check and the
model client) moves here in a follow-up. The package exists first so that a
connector app's Release Gate, which checks out application-sdk `main` sparse
(`release-gate.yaml`), already holds this directory by the time
`connector_reviewer` imports it.
"""
