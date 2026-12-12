"""connector-reviewer's names, handed to the shared engine (`reviewer_core`).

A connector app is reviewed in its own repository, so the names differ from
lens's everywhere a person or a log reader sees them (FORK.md, "Names").
"""

from __future__ import annotations

from reviewer_core.bundle import Layout
from reviewer_core.identity import Identity
from reviewer_core.trace import Trace

IDENTITY = Identity(
    name="connector-reviewer", gateway_key_env="CONNECTOR_REVIEWER_GATEWAY_KEY"
)
trace = Trace(IDENTITY.name)

# The standard connector app layout: modules under `app/` (mirrored by a
# `tests/app/` tier), the Pkl contract one cluster, the root build files one.
LAYOUT = Layout(
    source_root="app",
    test_tiers=("unit", "integration", "e2e", "functional", "app"),
    one_cluster=("contract",),
    build_cluster=True,
)
