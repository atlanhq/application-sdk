"""Output collector for structured workflow outputs.

This module provides the OutputCollector class which collects metrics and
artifacts during workflow and activity execution. The SDK's output interceptor
automatically manages collectors and merges their contents into the workflow's
return dict.
"""

import contextvars
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from application_sdk._logging import get_logger
from application_sdk.outputs.models import Artifact, Metric

__all__ = [
    "OutputCollector",
    "current_outputs",
    "get_outputs",
]


_logger = get_logger(__name__)


class OutputCollector:
    """Collects metrics and artifacts during workflow or activity execution.

    The OutputCollector is the primary interface for activities and workflows
    to record metrics and artifacts. Use get_outputs() to obtain the collector
    for the current execution context.

    The SDK's output interceptor handles:
    - Creating fresh collectors for each activity/workflow execution
    - Carrying each activity's outputs back to the workflow on the
      activity's own result
    - Merging all collected outputs into the workflow's return value

    Example:
        >>> from application_sdk.outputs import get_outputs, Metric
        >>> collector = get_outputs()
        >>> collector.add_metric(Metric(name="rows-processed", value=1000))
        >>> collector.add_metric(Metric(name="rows-processed", value=500))
        >>> # Numeric metrics with same name are summed: 1500
    """

    def __init__(self) -> None:
        """Initialize an empty output collector."""
        self._metrics: dict[str, Metric] = {}
        self._artifacts: dict[str, Artifact] = {}

    def add_metric(self, metric: Metric) -> None:
        """Add or accumulate a metric.

        If a metric with the same name exists:
        - Both numeric (int/float): values are summed
        - Otherwise: last write wins

        Args:
            metric: The metric to add or accumulate.
        """
        if metric.name in self._metrics:
            existing = self._metrics[metric.name]
            if isinstance(metric.value, (int, float)) and isinstance(
                existing.value, (int, float)
            ):
                self._metrics[metric.name] = Metric(
                    name=metric.name,
                    value=existing.value + metric.value,
                    display_name=metric.display_name or existing.display_name,
                )
                return
        self._metrics[metric.name] = metric

    def numeric_metric(self, name: str) -> int | float:
        """The summed value of a numeric metric, or ``0`` when absent or non-numeric."""
        metric = self._metrics.get(name)
        if metric is None or not isinstance(metric.value, (int, float)):
            return 0
        return metric.value

    def add_artifact(self, artifact: Artifact) -> None:
        """Add an artifact reference.

        If an artifact with the same name exists, last write wins.

        Args:
            artifact: The artifact reference to add.
        """
        self._artifacts[artifact.name] = artifact

    def merge(self, other: "OutputCollector") -> None:
        """Merge another collector's contents into this one.

        Metrics are merged using add_metric semantics (numeric values sum).
        Artifacts use last-write-wins from the other collector.

        Args:
            other: The collector to merge from.
        """
        for metric in other._metrics.values():
            self.add_metric(metric)
        for artifact in other._artifacts.values():
            self.add_artifact(artifact)

    def to_dict(self) -> dict[str, Any]:
        """Serialize collected outputs to a namespaced dict.

        Returns:
            Dict with "metrics" and/or "artifacts" namespaces.
            Empty namespaces are omitted.

        Example:
            >>> collector.add_metric(Metric(name="count", value=100))
            >>> collector.to_dict()
            {'metrics': {'count': 100}}
        """
        result: dict[str, Any] = {}
        if self._metrics:
            result["metrics"] = {}
            for m in self._metrics.values():
                if m.display_name:
                    result["metrics"][m.name] = {
                        "value": m.value,
                        "display_name": m.display_name,
                    }
                else:
                    result["metrics"][m.name] = m.value
        if self._artifacts:
            result["artifacts"] = {}
            for a in self._artifacts.values():
                if a.display_name:
                    result["artifacts"][a.name] = {
                        "path": a.path,
                        "display_name": a.display_name,
                    }
                else:
                    result["artifacts"][a.name] = a.path
        return result

    @classmethod
    def from_dict(
        cls,
        metrics: Mapping[str, Any] | None,
        artifacts: Mapping[str, Any] | None,
    ) -> "OutputCollector":
        """Rebuild a collector from the namespaces ``to_dict()`` produces.

        The output interceptor uses this on the workflow side to read back the
        ``metrics`` / ``artifacts`` an activity carried on its result. Entries
        are either a plain value / path, or ``{"value"|"path": ...,
        "display_name": ...}`` when a display name was set. Entries in any
        other shape are skipped with a warning rather than raised, so one
        malformed entry never costs the rest.

        Args:
            metrics: The ``metrics`` namespace, or None.
            artifacts: The ``artifacts`` namespace, or None.

        Returns:
            A collector holding the parsed metrics and artifacts.
        """
        collector = cls()
        for name, raw in (metrics or {}).items():
            try:
                if isinstance(raw, Mapping):
                    metric = Metric(
                        name=name,
                        value=raw["value"],
                        display_name=raw.get("display_name"),
                    )
                else:
                    metric = Metric(name=name, value=raw)
            except (KeyError, ValidationError):
                _logger.warning(
                    "Skipping malformed carried metric %s", name, exc_info=True
                )
                continue
            collector.add_metric(metric)
        for name, raw in (artifacts or {}).items():
            try:
                if isinstance(raw, Mapping):
                    artifact = Artifact(
                        name=name,
                        path=raw["path"],
                        display_name=raw.get("display_name"),
                    )
                else:
                    artifact = Artifact(name=name, path=raw)
            except (KeyError, ValidationError):
                _logger.warning(
                    "Skipping malformed carried artifact %s", name, exc_info=True
                )
                continue
            collector.add_artifact(artifact)
        return collector

    def merge_with(self, base: dict[str, Any]) -> dict[str, Any]:
        """Merge collected outputs into an existing return dict.

        Args:
            base: The original return dict from the workflow.

        Returns:
            New dict containing base keys plus collected outputs.
        """
        return {**base, **self.to_dict()}

    def has_data(self) -> bool:
        """Check if any outputs have been collected.

        Returns:
            True if any metrics or artifacts have been added.
        """
        return bool(self._metrics or self._artifacts)


current_outputs: contextvars.ContextVar[OutputCollector | None] = (
    contextvars.ContextVar("workflow_outputs", default=None)
)


def get_outputs() -> OutputCollector:
    """Get the output collector for the current execution context.

    Call add_metric() / add_artifact() on the returned collector.
    The SDK interceptor handles everything else automatically.

    Returns:
        OutputCollector: The collector for the current activity or workflow.
            Creates a new collector if one doesn't exist for this context.

    Example:
        >>> from application_sdk.outputs import get_outputs, Metric, Artifact
        >>> outputs = get_outputs()
        >>> outputs.add_metric(Metric(name="tables-extracted", value=150))
        >>> outputs.add_artifact(Artifact(name="debug-logs", path="artifacts/debug.tgz"))
    """
    collector = current_outputs.get()
    if collector is None:
        collector = OutputCollector()
        current_outputs.set(collector)
    return collector
