"""The allowlist README and PR wiring stay in step with validate_allowlist.py.

The README once said CRITICAL 60 days / HIGH 90 days and listed five required
fields while the validator enforced 7 / 30 days and seven fields; the validator
also ran on no PR. An approver who followed the README landed an entry the
vuln-triage rover's next run then rejected (FND-5244). These guards keep the
README's numbers equal to ``_expiry_policy``, its required-field table equal to
``REQUIRED_FIELDS``, and PR Checks running the validator on ``.security/**``.
"""

from __future__ import annotations

import json
import re

import validate_allowlist
import yaml
from _workflows import REPO_ROOT, job, load_workflow, steps

README = REPO_ROOT / ".security" / "README.md"
ALLOWLIST = REPO_ROOT / validate_allowlist.ALLOWLIST_PATH
VALIDATE_RUN = "python3 .github/scripts/validate_allowlist.py"


def _section(text: str, heading: str) -> str:
    """The body under ``heading`` up to the next heading of any level."""
    match = re.search(rf"^#+ {re.escape(heading)}\n(.*?)(?=^#+ |\Z)", text, re.M | re.S)
    assert match, f"{README} has no '{heading}' heading"
    return match.group(1)


def test_readme_expiry_windows_equal_expiry_policy() -> None:
    policy = json.loads(ALLOWLIST.read_text(encoding="utf-8"))["_expiry_policy"]
    rules = _section(README.read_text(encoding="utf-8"), "Rules")
    stated = {
        sev: int(days)
        for sev, days in re.findall(r"^\s*- (CRITICAL|HIGH): (\d+) days?$", rules, re.M)
    }
    assert stated == policy, (
        f"{README} Rules state {stated}; _expiry_policy in {ALLOWLIST} is {policy}"
    )


def test_readme_required_fields_equal_validator() -> None:
    table = _section(README.read_text(encoding="utf-8"), "Required fields")
    stated = re.findall(r"^\| `([a-z_]+)` \| yes \|", table, re.M)
    assert stated == validate_allowlist.REQUIRED_FIELDS, (
        f"{README} lists required fields {stated}; "
        f"validate_allowlist.REQUIRED_FIELDS is {validate_allowlist.REQUIRED_FIELDS}"
    )


def test_pr_checks_runs_the_validator_on_allowlist_changes() -> None:
    doc = load_workflow("pull_request.yaml")

    changes = job(doc, "changes")
    assert "allowlist" in changes["outputs"], "changes job exports no 'allowlist'"
    filter_step = next(s for s in steps(changes) if s.get("id") == "filter")
    filters = yaml.safe_load(filter_step["with"]["filters"])
    assert ".security/**" in filters["allowlist"]
    assert ".github/scripts/validate_allowlist.py" in filters["allowlist"]

    validate = job(doc, "validate-allowlist")
    assert "needs.changes.outputs.allowlist == 'true'" in validate["if"]
    runs = [s.get("run") for s in steps(validate)]
    assert VALIDATE_RUN in runs, f"validate-allowlist runs {runs}"
