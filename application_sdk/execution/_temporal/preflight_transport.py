"""The preflight gate's seam to an app's handler (FND-3280).

Both names now live in :mod:`application_sdk.preflight.transport`, beside the
runner that calls through them (FND-4113), so the api distribution can import
them without Temporal. They are re-exported here so existing imports keep
working.
"""

from __future__ import annotations

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from application_sdk.preflight.transport import (
        InProcessPreflightTransport as InProcessPreflightTransport,
    )
    from application_sdk.preflight.transport import (
        PreflightTransport as PreflightTransport,
    )

__all__ = ["InProcessPreflightTransport", "PreflightTransport"]
