"""Platform checks: rows the platform adds to a handler's preflight verdict.

The runner (:mod:`application_sdk.preflight.runner`) calls each registered
:class:`~application_sdk.preflight.runner.PlatformCheck` after the handler
answered. Each surface registers its own:

- **Gate** (``execution/_temporal/preflight_gate.py``): run-path object-store
  access, when the app opts in with ``App.preflight_verify_storage``.
- **SDR** (``execution/_temporal/sdr.py``): the customer's secret store and
  object stores, for the test-connection UI.
- **API host**: none. It has no app object store (its S3 role is open in
  FND-3841) and no secret store.

The storage checks share :class:`StoragePlatformCheck`, which holds what must
not differ between surfaces: a check never raises, and a failed store changes
the verdict only through :func:`downgrade_on_storage_failure`. What does
differ (which stores, the row names and copy, and whether to probe behind a
verdict that is already ``NOT_READY``) is each surface's subclass. The probes
themselves live in :mod:`application_sdk.storage.preflight` and are imported
by those subclasses at call time, so this module imports no storage or worker
code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from application_sdk._logging import get_logger
from application_sdk.handler.contracts import PreflightOutput, PreflightStatus

if TYPE_CHECKING:
    from application_sdk.errors.wire import FailureDetails
    from application_sdk.preflight.runner import RunBudget

__all__ = ["StoragePlatformCheck", "downgrade_on_storage_failure"]

logger = get_logger(__name__)


def downgrade_on_storage_failure(
    result: PreflightOutput, error: FailureDetails, *, message: str | None = None
) -> bool:
    """The one rule for a failed store: ``READY`` and ``PARTIAL`` become ``NOT_READY``.

    Both verdicts let a run proceed, and a run that cannot upload its artifacts
    is doomed whichever of the two the handler returned, so both downgrade.
    The aggregate ``result.error`` is pinned to *error*, the first failed
    store's: the downgrade is why the verdict is ``NOT_READY``, and
    ``PreflightOutput.error`` is defined as exactly that reason, so a failed
    advisory handler row on a ``PARTIAL`` verdict must not take the banner.
    *message*, when given, replaces the verdict's message the same way (SDR's
    UI banner reads it).

    A verdict the handler already returned ``NOT_READY`` keeps its own reason:
    the source failing is news before the store failing is.

    Returns ``True`` when the verdict was downgraded.
    """
    if result.status is PreflightStatus.NOT_READY:
        return False
    result.status = PreflightStatus.NOT_READY
    result.error = error
    if message is not None:
        result.message = message
    return True


class StoragePlatformCheck(ABC):
    """Object-store access as a platform check on the preflight runner.

    Satisfies :class:`application_sdk.preflight.runner.PlatformCheck`. Each
    worker surface subclasses it for its own probe set and rows; this base
    owns what must not differ between them: the check never raises (a checker
    that breaks leaves the handler's verdict as it was and says so through
    :meth:`_could_not_check`), and a failed store downgrades the verdict only
    through :func:`downgrade_on_storage_failure`.
    """

    def reserve_seconds(self, remaining: float) -> float:
        """Seconds held back from the handler's advertised budget. None by default."""
        return 0.0

    async def append(self, result: PreflightOutput, budget: RunBudget) -> bool:
        """Append this surface's storage rows to *result*. Never raises.

        Returns ``True`` when a store failed and the verdict was downgraded.
        """
        try:
            return await self._append(result, budget)
        except Exception as exc:
            logger.warning(
                "Storage preflight checks could not run; leaving the handler's "
                "verdict unchanged",
                exc_info=True,
            )
            # Guarded too: a result this cannot mutate must not turn the
            # fail-open into a raise.
            try:
                self._could_not_check(result, exc)
            # conformance: ignore[E004] the checker failure was already logged at WARNING above; only its advisory row is lost
            except Exception:
                logger.debug(
                    "Could not record the storage-check failure", exc_info=True
                )
            return False

    @abstractmethod
    async def _append(self, result: PreflightOutput, budget: RunBudget) -> bool:
        """Probe and append this surface's rows; may raise."""

    def _could_not_check(self, result: PreflightOutput, exc: Exception) -> None:  # noqa: B027 — optional hook, no-op by default
        """Record on *result* that the checker itself failed. Nothing by default."""
