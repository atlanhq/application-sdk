import logging
from time import time
from typing import TYPE_CHECKING, Any, ClassVar

from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider

from application_sdk import _deprecation
from application_sdk.constants import (
    ENABLE_OBSERVABILITY_STORE_SINK,
    METRICS_BATCH_SIZE,
    METRICS_FILE_NAME,
    METRICS_FLUSH_INTERVAL_SECONDS,
    SEGMENT_API_URL,
    SEGMENT_BATCH_SIZE,
    SEGMENT_BATCH_TIMEOUT_SECONDS,
    SEGMENT_DEFAULT_USER_ID,
    SEGMENT_WRITE_KEY,
    SERVICE_NAME,
)
from application_sdk.observability.background_loop import (  # noqa: F401 — re-exported (named here before FND-4918)
    BackgroundTask,
    _register_exit_flush,
)
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.observability.models import MetricRecord
from application_sdk.observability.models import MetricType as _MetricType
from application_sdk.observability.observability import AtlanObservability
from application_sdk.observability.segment_client import SegmentClient
from application_sdk.observability.utils import (
    build_otel_resource,
    get_metric_labels,
    get_observability_dir,
    self_failure_logger,
)

__all__ = [
    "AtlanMetricsAdapter",
    "MetricType",
    "get_metrics",
]


# MetricRecord and MetricType are imported from models.py to avoid circular dependencies
logger = get_logger(__name__)


class AtlanMetricsAdapter(AtlanObservability[MetricRecord]):
    """A metrics adapter for Atlan that extends AtlanObservability.

    This adapter provides functionality for recording, processing, and exporting
    metrics to various backends including OpenTelemetry, Segment API, and gzip-compressed NDJSON files.

    Features:
    - Metric recording with labels and units
    - OpenTelemetry integration
    - Segment API integration
    - Periodic metric flushing
    - Console logging
    - Gzip-compressed NDJSON file storage
    """

    _otel_setup_failed_logged: ClassVar[bool] = False

    @classmethod
    def _reset_for_testing(cls) -> None:
        """Reset initialization state for test isolation."""
        cls._stop_class_flushes_for_testing()
        cls._otel_setup_failed_logged = False

    def __init__(self):
        """Initialize the metrics adapter with configuration and setup.

        This initialization:
        - Sets up base observability configuration
        - Configures date-based file settings
        - Initializes OpenTelemetry metrics if enabled
        - Initializes Segment API client if enabled
        - Starts periodic flush task for metric buffering
        """
        super().__init__(
            batch_size=METRICS_BATCH_SIZE,
            flush_interval=METRICS_FLUSH_INTERVAL_SECONDS,
            data_dir=get_observability_dir(),
            file_name=METRICS_FILE_NAME,
        )

        # Prometheus is the canonical metrics surface and is always on.
        self._otel_metrics_enabled = False
        self._setup_otel_metrics()

        # Initialize Segment client (enabled automatically if write key is present)
        self.segment_client = SegmentClient(
            write_key=SEGMENT_WRITE_KEY,
            api_url=SEGMENT_API_URL,
            default_user_id=SEGMENT_DEFAULT_USER_ID,
            batch_size=SEGMENT_BATCH_SIZE,
            batch_timeout_seconds=SEGMENT_BATCH_TIMEOUT_SECONDS,
        )
        # No atexit close for the Segment client: its worker runs on the shared
        # observability loop, whose one shutdown at exit sends the last batch.

        self._ensure_periodic_flush()

    def _setup_otel_metrics(self):
        """Set up the OpenTelemetry MeterProvider with the Prometheus reader.

        Production exposes metrics via Prometheus only — both server scrape
        (FastAPI ``/metrics``) and worker push (Pushgateway) read from
        ``prometheus_client.REGISTRY``, which the ``PrometheusMetricReader``
        writes to.
        """
        try:
            from application_sdk.observability._prometheus_enrichment import (  # noqa: PLC0415 — cold path: prometheus exporter only loaded during MeterProvider setup
                EnrichedPrometheusMetricReader,
            )

            resource = build_otel_resource()
            # EnrichedPrometheusMetricReader inlines a single Resource
            # attribute — ``app.name`` — onto every series so PromQL can
            # filter by connector identity without a ``target_info`` join.
            # Every other Resource attribute (app.type, app.version,
            # app.release_id, app.sdk_version, app.release_channel, k8s.*)
            # is reachable via the ``target_info`` gauge through a query-time
            # ``* on(instance) group_left(...)`` join. See the cardinality
            # rationale in observability/utils.py:METRIC_ENRICHMENT_KEYS.
            self._prometheus_reader = EnrichedPrometheusMetricReader(resource=resource)
            readers = [self._prometheus_reader]

            if ENABLE_OBSERVABILITY_STORE_SINK:
                from application_sdk.observability._objectstore_metric_reader import (  # noqa: PLC0415 — cold path
                    create_objectstore_metric_reader,
                )

                self._objectstore_reader = create_objectstore_metric_reader()
                readers.append(self._objectstore_reader)

            # Shut down by the observability exit flush, not OTel's own atexit
            # handler: the object-store reader's last export uploads, and at
            # atexit the thread pools that upload needs are already closed.
            self.meter_provider = MeterProvider(
                resource=resource,
                metric_readers=readers,
                shutdown_on_exit=False,
            )
            _register_exit_flush(self.meter_provider.shutdown)
            metrics.set_meter_provider(self.meter_provider)
            self.meter = self.meter_provider.get_meter(SERVICE_NAME)
            self._otel_metrics_enabled = True
            AtlanMetricsAdapter._otel_setup_failed_logged = False
            logging.info("Prometheus metrics reader enabled")
        except Exception:
            self._otel_metrics_enabled = False
            if not AtlanMetricsAdapter._otel_setup_failed_logged:
                logging.warning("Failed to setup OTel meter provider", exc_info=True)
                AtlanMetricsAdapter._otel_setup_failed_logged = True

    async def _flush_buffer(self) -> None:
        await super()._flush_buffer()
        await self.segment_client.flush()

    def process_record(self, record: Any) -> dict[str, Any]:
        """Process a metric record into a standardized dictionary format.

        Args:
            record (Any): Input metric record, can be MetricRecord or dict

        Returns:
            Dict[str, Any]: Standardized dictionary representation of the metric

        This method ensures metrics are properly formatted for storage in METRICS_FILE_NAME.
        It converts the MetricRecord into a dictionary with all necessary fields.
        """
        if isinstance(record, MetricRecord):
            # Convert the record to a dictionary with all fields
            metric_dict = {
                "timestamp": record.timestamp,
                "name": record.name,
                "value": record.value,
                "type": record.type.value,
                "labels": record.labels,
                "description": record.description,
                "unit": record.unit,
            }
            return metric_dict
        return record

    def export_record(self, record: Any) -> None:
        """Export a metric record to external systems.

        Args:
            record (Any): Metric record to export

        This method:
        - Validates the record is a MetricRecord
        - Sends to OpenTelemetry if enabled
        - Sends to Segment API if enabled
        - Logs to console
        """
        if not isinstance(record, MetricRecord):
            return

        # Always emit through the OTel meter — Prometheus reader picks it up.
        self._send_to_otel(record)

        # Send to Segment (client handles enable/disable internally)
        self.segment_client.send_metric(record)

        # Log to console
        self._log_to_console(record)

    def _send_to_otel(self, metric_record: MetricRecord):
        """Send metric to OpenTelemetry.

        Args:
            metric_record (MetricRecord): Metric record to send

        This method:
        - Creates appropriate metric type (counter, gauge, or histogram)
        - Adds/records the metric value with labels
        - Handles errors gracefully

        Raises:
            Exception: If sending fails, logs error and continues
        """
        if not self._otel_metrics_enabled:
            return

        try:
            otel_attrs: dict[str, str | int | float | bool] = {}
            dropped: list[str] = []
            for k, v in metric_record.labels.items():
                if isinstance(v, (str, int, float, bool)):
                    otel_attrs[k] = v
                else:
                    dropped.append(k)
            if dropped:
                logger.warning(
                    "Dropping non-scalar label values for metric %s: %s. "
                    "OTel attributes must be str/int/float/bool — coerce upstream.",
                    metric_record.name,
                    dropped,
                )
            if metric_record.type == _MetricType.COUNTER:
                counter = self.meter.create_counter(
                    name=metric_record.name,
                    description=metric_record.otel_description,
                    unit=metric_record.otel_unit,
                )
                counter.add(metric_record.value, otel_attrs)
            elif metric_record.type == _MetricType.GAUGE:
                gauge = self.meter.create_gauge(
                    name=metric_record.name,
                    description=metric_record.otel_description,
                    unit=metric_record.otel_unit,
                )
                gauge.set(metric_record.value, otel_attrs)
            elif metric_record.type == _MetricType.HISTOGRAM:
                histogram = self.meter.create_histogram(
                    name=metric_record.name,
                    description=metric_record.otel_description,
                    unit=metric_record.otel_unit,
                )
                histogram.record(metric_record.value, otel_attrs)
        except Exception:
            self_failure_logger.warning(
                "Error sending metric to OpenTelemetry", exc_info=True
            )

    def _log_to_console(self, metric_record: MetricRecord):
        """Log metric to console using the logger.

        Args:
            metric_record (MetricRecord): Metric record to log

        This method:
        - Formats metric information into a readable string
        - Includes name, value, type, labels, description, and unit
        - Uses the metric-specific logger level

        Raises:
            Exception: If logging fails, logs error and continues
        """

        try:
            log_message = (
                f"{metric_record.name} = {metric_record.value} "
                f"({metric_record.type.value})"
            )
            if metric_record.labels:
                log_message += f" Labels: {metric_record.labels}"
            if metric_record.description:
                log_message += f" Description: {metric_record.description}"
            if metric_record.unit:
                log_message += f" Unit: {metric_record.unit}"
            logger = get_logger()
            logger.metric(log_message)
        except Exception:
            self_failure_logger.warning(
                "Error logging metric to console", exc_info=True
            )

    def record_metric(
        self,
        name: str,
        value: float,
        metric_type: _MetricType,
        labels: dict[str, str | int | float | bool],
        description: str | None = None,
        unit: str | None = None,
    ):
        """Record a metric with the given parameters.

        Args:
            name (str): Name of the metric
            value (float): Numeric value of the metric
            metric_type (str): Type of metric (counter, gauge, or histogram)
            labels: Key-value pairs for metric dimensions. Values must be
                str/int/float/bool — OTel attributes do not accept other types.
                Not modified: the context labels from ``get_metric_labels()``
                are merged into a copy.
            description (Optional[str]): Optional description of the metric
            unit (Optional[str]): Optional unit of measurement

        This method:
        - Creates a MetricRecord with current timestamp
        - Adds the record to the buffer for processing
        - Handles errors gracefully

        Raises:
            Exception: If recording fails, logs error and continues
        """
        # Merge into a copy: callers often reuse one labels dict across calls,
        # and the context labels of one call must not leak into the next.
        merged_labels = {**labels, **get_metric_labels()}

        try:
            # Create metric record
            metric_record = MetricRecord(
                timestamp=time(),
                name=name,
                value=value,
                type=metric_type,
                labels=merged_labels,
                description=description,
                unit=unit,
            )

            # Add record using base class method
            self.add_record(metric_record)

        except Exception:
            self_failure_logger.warning("Error recording metric", exc_info=True)


# Create a singleton instance of the metrics adapter
_metrics_instance: AtlanMetricsAdapter | None = None


def get_metrics() -> AtlanMetricsAdapter:
    """Get or create a singleton instance of AtlanMetricsAdapter.

    Returns:
        AtlanMetricsAdapter: Singleton instance of the metrics adapter

    This function ensures only one instance of the metrics adapter exists
    throughout the application lifecycle.
    """
    global _metrics_instance
    if _metrics_instance is None:
        _metrics_instance = AtlanMetricsAdapter()
    return _metrics_instance


if TYPE_CHECKING:
    # Served at runtime by the deprecation __getattr__ below; bound here so
    # type checkers see the real type and __all__ names a defined symbol.
    from application_sdk.observability.models import MetricType

#: Names this module used to re-export (the retention-sweep constants from
#: ``application_sdk.constants``, and ``MetricType`` from its import); served
#: once more by ``__getattr__`` (PEP 562).
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "MetricType": (
        "application_sdk.observability.models.MetricType",
        "it was only ever re-exported here as a side effect of an import",
    ),
    "METRICS_RETENTION_DAYS": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported metric files",
    ),
    "METRICS_CLEANUP_ENABLED": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported metric files",
    ),
}


def _former_default(name: str) -> object:
    if name == "MetricType":
        return _MetricType
    from application_sdk.constants import (  # noqa: PLC0415 — only reached on a deprecated access
        _DEPRECATED_CONSTANT_VALUES,
    )

    return _DEPRECATED_CONSTANT_VALUES[name]


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0", resolve=_former_default
)
