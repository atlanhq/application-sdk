# Security Allowlist

All CVE exceptions for the SDK base image are managed centrally in `base-allowlist.json` in **this repository**. Per-repo allowlists are not supported — connector repos must not create their own `.security/allowlist.json`.

## Who writes entries

The vuln-triage rover (`.github/scripts/vuln_triage/`) writes entries. It classifies each finding, opens a Linear ticket, and opens an allowlist PR that starts the remediation SLA. Write an entry by hand only when that flow cannot. A hand-written entry must pass the same validator the rover runs: `.github/scripts/validate_allowlist.py`. The validator checks **every** entry in the file, so one bad entry blocks the rover's next PR for all new findings.

PR Checks runs the validator on every PR that touches `.security/**` (the `Validate CVE Allowlist` job). Run it locally before pushing:

```bash
python3 .github/scripts/validate_allowlist.py
```

## Format

```json
{
  "CVE-2026-12345": {
    "package": "affected-package",
    "severity": "HIGH",
    "reason": "Case 2: no upstream fix for affected-package yet; upstream is maintained.",
    "expires": "2026-12-31",
    "added_by": "@your-github-handle",
    "case": 2,
    "ticket": "BLDX-1234"
  }
}
```

### Required fields

| Field | Required | Description |
|-------|----------|-------------|
| `package` | yes | Affected package name |
| `severity` | yes | `CRITICAL` or `HIGH`. MEDIUM and LOW are never allowlisted; they are tracked on Linear tickets only. |
| `reason` | yes | Why this CVE is acceptable for now, and what clears it |
| `expires` | yes | ISO date (`YYYY-MM-DD`), within the severity's SLA window (see Rules). After this date the gate treats the CVE as a new finding and blocks merge. |
| `added_by` | yes | GitHub handle of the person (or automation) that added the entry |
| `case` | yes | Vuln-triage classification, `1`–`4` (see below) |
| `ticket` | yes | Linear identifier of the ticket driving the fix, e.g. `BLDX-1234` |

### Optional fields

| Field | Description |
|-------|-------------|
| `fix_pr` | `https://` URL of the PR that fixes the CVE |
| `re_evaluation_trigger` | One of `fix_released`, `quarterly`, `expiry`, `kev_listed` |
| `fix_available_date` | ISO date (`YYYY-MM-DD`) the upstream fix shipped |
| `suppressed` | Boolean |

### Cases

From `.github/scripts/vuln_triage/classify.py`:

| Case | Meaning |
|------|---------|
| `1` | Our dependency, and a fix is available: a bump PR clears it |
| `2` | No fix yet and upstream is maintained, or the package is vendored or pinned by something we depend on |
| `3` | No fix, and upstream looks unmaintained |
| `4` | Only in the base image: clears on an `app-runtime-base` rebuild |

## Rules

- The expiry window is the remediation SLA. The validator rejects an `expires` later than this many days after **the day it runs**:
  - CRITICAL: 7 days
  - HIGH: 30 days
- The SLA itself runs from **first detection**, the day the Linear `ticket` was created, and the rover sets `expires` to that date plus the window. The validator cannot see the ticket, so it does not check this. When you write an entry by hand, count from the ticket's creation date, not from today: a HIGH ticket opened 20 days ago gets an `expires` 10 days from now.
- These numbers come from `_expiry_policy` in `base-allowlist.json`. Change them there, and update this list in the same PR (a test in `.github/scripts/tests/test_security_readme.py` fails if they differ).
- `expires` must not be in the past. Remove or renew an expired entry.
- The file must exist. The validator fails if `base-allowlist.json` is missing, because the fleet Trivy gate stops blocking when it cannot read the file from `main`.
- Keys starting with `_` (such as `_comment`, `_expiry_policy`) are metadata. The gate and the validator skip them.
- To renew an entry, update `expires` within the window above and confirm the CVE is still unresolvable.

## Gate behaviour

The Trivy gate in `.github/workflows/trivy-container.yaml` sparse-checks out `.security/` from `atlanhq/application-sdk@main` at runtime, so all connector repos always use the latest centralized allowlist without any local changes required.

| Finding state | Gate outcome |
|---|---|
| Not in base-allowlist | **Fails** (new vulnerability — add entry or fix the CVE) |
| In base-allowlist, not expired | Passes (listed as allowlisted) |
| In base-allowlist, expired | **Fails** (entry needs renewal or the CVE should be fixed) |
| base-allowlist unavailable | Findings reported but gate does not block |
