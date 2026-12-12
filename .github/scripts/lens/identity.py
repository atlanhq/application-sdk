"""lens's names, handed to the shared engine (`reviewer_core`)."""

from __future__ import annotations

from reviewer_core.bundle import Layout
from reviewer_core.identity import Identity
from reviewer_core.trace import Trace

IDENTITY = Identity(name="lens", gateway_key_env="LENS_GATEWAY_KEY")
trace = Trace(IDENTITY.name)

# application-sdk: modules under `application_sdk/`, its public API; tests by tier.
LAYOUT = Layout(source_root="application_sdk", public=True)
