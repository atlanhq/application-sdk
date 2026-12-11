"""The preflight scenario matrix F016 grades, and which of it the SDK owns.

Plain data with no imports, so the static suite can read it without pytest
installed; ``conformance.preflight_testing`` re-exports it as ``SCENARIOS``.
"""

from __future__ import annotations

F016_SCENARIOS: tuple[str, ...] = (
    "healthy",
    "mandatory_failure",
    "advisory_failure",
    "recoverable_transient",
    "persistent_failure",
    "mixed_resources",
    "extraction_fallback",
    "credential_entrypoint_shapes",
    "no_probe",
    "hung_probe",
    "cancellation_cleanup",
    "budget_retry",
    "typed_safe_output",
)

SCENARIOS: dict[str, tuple[str, ...]] = {"F016": F016_SCENARIOS}

SDK_OWNED_SCENARIOS: dict[str, str] = {
    "hung_probe": "hung_probe",
    "cancellation_cleanup": "cancellation",
    "budget_retry": "budget_overrun",
}
"""F016 scenarios whose behaviour the SDK's preflight runner owns, mapped to
the ``application_sdk.testing.preflight_harness.PreflightFault`` that proves
it. The probe is injected in place of the app's handler, so the result is the
same for every app: the SDK proves it once, in its own suite, and F016 stops
asking each app for it from :data:`SDK_OWNED_SCENARIOS_FLOOR`. Every other
scenario is app-owned: it drives the app's own handler and stays required.
"""

SDK_OWNED_SCENARIOS_FLOOR: tuple[int, ...] = (3, 65, 0)
"""The first ``atlan-application-sdk`` release whose own tests prove the
:data:`SDK_OWNED_SCENARIOS` through the scenario harness. An app whose
``uv.lock`` resolves an older SDK, or none F016 can read, still owes them."""
