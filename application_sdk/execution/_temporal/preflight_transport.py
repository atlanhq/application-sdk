"""The preflight gate's seam to an app's handler (FND-3280).

Both names now live in :mod:`application_sdk.preflight.transport`, beside the
runner that calls through them (FND-4113), so the api distribution can import
them without Temporal. They are re-exported here so existing imports keep
working, with the handler contracts this module has always re-exported.

The imports stay at module level, outside any ``imports_passed_through``
block: nothing here imports Temporal any more, and the symbol-removal gate
follows only a top-level re-export to the class it names.
"""

from __future__ import annotations

from application_sdk.handler.contracts import PreflightInput as PreflightInput
from application_sdk.handler.contracts import PreflightOutput as PreflightOutput
from application_sdk.handler.contracts import WarmupInput as WarmupInput
from application_sdk.handler.contracts import (
    WarmupObservation as WarmupObservation,
)
from application_sdk.preflight.transport import (
    InProcessPreflightTransport as InProcessPreflightTransport,
)
from application_sdk.preflight.transport import (
    PreflightTransport as PreflightTransport,
)
