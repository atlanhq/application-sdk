"""Preflight, shared by every surface that runs an app's checks.

:mod:`application_sdk.preflight.policy` holds which failure categories a hard
gate blocks on, retries, or never blocks on, and what a warmup probe's raise
does. It is the one written form of that policy: the gate, the handler-side
attribution and the documentation tables all read it.

:mod:`application_sdk.preflight.runner` runs an app's handler checks once, in a
budget, through :mod:`application_sdk.preflight.transport`, and reports what
happened. A surface decides what that means with the policy.

Nothing here imports Temporal, storage or worker code, so the api distribution
can import it.
"""

from application_sdk.preflight import policy

__all__ = ["policy"]
