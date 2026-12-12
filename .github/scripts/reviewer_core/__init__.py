"""The review engine lens and connector-reviewer share.

lens (`.github/scripts/lens`) reviews application-sdk itself; connector-reviewer
(`.github/scripts/connector_reviewer`) reviews the connector app repos. Both run
the same engine: diff parsing, the index, triage, file selection, bundling, the
context builders, the approach check and the model client with its spend cap
and secret redaction. It lives here once, so a fix reaches both reviewers.

What differs between the two is passed in, never read from a global: each
reviewer's names (`identity.Identity`), its repository layout
(`bundle.Layout`), its exclude list and its public-API root. Both reviewers'
tests run in one process, so nothing here may hold a reviewer's identity as
module state. `.github/connector-reviewer/FORK.md` lists what still differs
outside this package.

Imported as `reviewer_core` (absolute): each reviewer runs as
`python -m <package>` from `.github/scripts`, which puts this package beside it
on `sys.path`. Standard library only.
"""
