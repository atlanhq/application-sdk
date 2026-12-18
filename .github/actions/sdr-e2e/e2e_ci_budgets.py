"""Pytest plugin: raise the full-DAG e2e poll budgets for CI legs (FND-6519).

The publish app's ``metastore-od`` worker pool scales from zero and must run on
an on-demand workflows node. When no such node is up, a cold start waits for one
to be provisioned and for the image to be pulled: about 2-4 minutes, on top of
about a minute for the main publish worker. The platform team confirmed this is
expected behaviour, and the same on customer tenants. Before 2026-12-07 a
long-lived node on the CI test tenants happened to stay busy and warm; a routine
node-image refresh replaced it, and since then most e2e runs pay the full cold
start. Publish then sits ``Running`` past the harness's 300s progress watchdog
and a healthy run, or its seed step, fails as ``DAGProgressStalledError``.

The budgets are class defaults inside the harness, so changing them in the SDK
only reaches a connector after its own SDK bump. This plugin is loaded by the
``sdr-e2e`` action, which every connector runs from SDK ``main``, so it applies
to every connector on its next run whatever SDK version it has locked.

What it does, before any test runs:

* ``ae_poll_timeout_seconds`` is raised to :data:`AE_POLL_TIMEOUT_SECONDS`. The
  progress watchdog is derived from it (a third, floored at 300s and capped at
  1800s), so it rises from 300s to 600s without being pinned. Pinning it could
  break a suite that set a smaller ceiling of its own: the harness refuses a
  watchdog that is not below the ceiling.
* ``ae_stall_grace_seconds`` (how long the first node may take to start) is
  raised to :data:`AE_STALL_GRACE_SECONDS`, because Automation Engine's own
  worker on those tenants also cold-starts.

Only ever raises, and only the base classes: a suite that sets one of these on
its own class keeps its value. A harness that is missing, or one of these
attributes that does not exist on it, is skipped.

The seed step polls with the same budgets, so it is covered too. Revisit if the
harness learns to tell a node waiting for a worker from a stuck one, which would
make a fixed allowance for cold starts unnecessary.
"""

from __future__ import annotations

import importlib
import logging
import warnings
from typing import Any

logger = logging.getLogger(__name__)

#: Poll ceiling for the whole DAG. 1800s puts the derived watchdog at 600s,
#: above the ~430s longest healthy publish measured on the test tenants (a
#: ~60s publish-worker start plus a ~95-160s node provision, a 14-41s image
#: pull and the work itself).
AE_POLL_TIMEOUT_SECONDS = 1800

#: How long the first DAG node may take to start before the harness reports
#: that nothing is polling its queue.
AE_STALL_GRACE_SECONDS = 300

#: (module, class) of every e2e base the harness has shipped. The deprecated
#: full-DAG base still backs some connectors' suites.
_BASES: tuple[tuple[str, str], ...] = (
    ("application_sdk.testing.e2e.base", "BaseE2ETest"),
    ("application_sdk.testing.full_dag.base", "BaseFullDAGE2ETest"),
)

#: Attribute -> the value it is raised to.
_RAISES: dict[str, int] = {
    "ae_poll_timeout_seconds": AE_POLL_TIMEOUT_SECONDS,
    "ae_stall_grace_seconds": AE_STALL_GRACE_SECONDS,
}


def _load(module: str, name: str) -> type | None:
    """The class, or ``None`` when this harness does not have it.

    Deprecation warnings are silenced for the import: a suite that runs with
    warnings as errors must not fail here because the plugin touched a
    deprecated base it does not use.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return getattr(importlib.import_module(module), name, None)
    # A missing or broken base only means there is nothing to raise there; the
    # suite reports its own import errors.
    except Exception:  # noqa: BLE001
        logger.debug("e2e CI budgets: %s.%s not importable", module, name)
        return None


def raise_budgets(bases: tuple[tuple[str, str], ...] = _BASES) -> dict[str, Any]:
    """Raise each budget on each base class that has it.

    Args:
        bases: (module, class) pairs to adjust.

    Returns:
        ``"<class>.<attribute>"`` -> ``(old, new)`` for every value changed.
    """
    changed: dict[str, Any] = {}
    for module, name in bases:
        cls = _load(module, name)
        if cls is None:
            continue
        for attribute, target in _RAISES.items():
            current = getattr(cls, attribute, None)
            if not isinstance(current, int) or isinstance(current, bool):
                continue
            if current >= target:
                continue
            setattr(cls, attribute, target)
            changed[f"{name}.{attribute}"] = (current, target)
    return changed


def pytest_configure(config: Any) -> None:
    """Raise the budgets once, before collection imports any suite."""
    del config
    changed = raise_budgets()
    if changed:
        logger.warning(
            "e2e CI budgets (FND-6519): raised %s for publish pool cold starts",
            ", ".join(f"{key} {old}s -> {new}s" for key, (old, new) in changed.items()),
        )
