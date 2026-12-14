"""The rule ID every app-identity finding is reported under."""

from __future__ import annotations

RULE_ID = "P074"

#: Where the derivation table is written down, quoted in every message.
ADR = "ADR-0026 (docs/adr/0026-app-names-derive-from-the-marketplace-name.md)"

#: What a suppression must say, quoted in every message (ADR-0026 rule 7).
SUPPRESSION_POLICY = (
    "Only an existing outlier may suppress this, with a reason that names its "
    "switch-over issue (FND-6331 for Power BI, FND-6332 for the rest); a new app "
    "or a new divergent name never gets a suppression."
)
