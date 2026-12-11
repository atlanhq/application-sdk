"""Task decorator for defining activities within Apps.

Tasks are operations with external side effects that need to be
executed as Temporal activities for durability and retry support.

Like Apps, Tasks follow the single-model contract pattern:
- One Input parameter (a pydantic model extending the Input base class)
- One Output return value (a pydantic model extending the Output base class)

This ensures type safety, proper serialization, and backwards compatibility.

Tasks support heartbeating for long-running operations:
- Auto-heartbeating sends periodic signals to Temporal (default: every 10s)
- Manual heartbeating allows progress tracking for resume on retry
- If heartbeats stop, Temporal restarts the activity (default: after 60s)
"""

import math
import re
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    NoReturn,
    TypeVar,
    cast,
    overload,
)

from application_sdk import _deprecation
from application_sdk.app._signature_validation import validate_contract_signature
from application_sdk.common._env import env_int
from application_sdk.contracts.base import Input, Output
from application_sdk.errors import _legacy_codes
from application_sdk.errors._legacy_codes import ErrorCode
from application_sdk.errors.base import _LegacyErrorCodeMixin
from application_sdk.errors.leaves import InvalidInputError
from application_sdk.observability.logger_adaptor import get_logger

if TYPE_CHECKING:
    from application_sdk.execution.progress import ProgressWatchdogMode
    from application_sdk.execution.retry import RetryPolicy

__all__ = [
    "get_task_metadata",
    "HEARTBEAT_TIMEOUT_ENV",
    "is_task",
    "task",
    "TaskContractError",
    "TaskDeclarationError",
    "TaskMetadata",
    "TaskMethod",
    "UnresolvableTaskAnnotationsError",
]


logger = get_logger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

# Sentinel for "use default" - allows None to mean "disable"
_USE_DEFAULT = object()

#: The ``start_to_close`` backstop, in seconds (ADR-0018 → *Rollout* step 3).
#:
#: 24 hours, and deliberately not a number anyone is meant to tune. Before this,
#: the default was 600s and every app overrode it with a guess — 2h, 6h, a
#: "weight class" — because the question it asks (*how long should this whole
#: activity take?*) scales with tenant size and is unanswerable at the desk. A
#: backstop asks nothing: it is the last-resort bound for an attempt that
#: something else should already have caught.
#:
#: What makes it safe to raise is the stall watchdog landing in the same
#: release: a wedged-but-alive attempt is now *detected* one
#: ``max_no_progress_seconds`` in, and killed there wherever an app enforces.
#: The regression this accepts, in warn mode, is that a wedge is contained by an
#: alert and a human rather than by the small ceiling that used to kill it
#: accidentally — see ADR-0018 → *Migration*.
_START_TO_CLOSE_BACKSTOP_SECONDS = 86_400

#: The default beat interval when a task declares no ``auto_heartbeat_seconds``.
_DEFAULT_AUTO_HEARTBEAT_SECONDS = 10

# Env-var-driven defaults for @task timeouts. Read once at import time so the
# value is stable for the process lifetime (same pattern as constants.py).
# Apps that need a different per-task value pass it explicitly to @task().
HEARTBEAT_TIMEOUT_ENV = "ATLAN_HEARTBEAT_TIMEOUT_SECONDS"
START_TO_CLOSE_TIMEOUT_ENV = "ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS"


def _load_default_heartbeat_timeout_seconds() -> int:
    """Read the fleet-wide heartbeat timeout. Warns and uses 60 when unusable.

    The floor is one second above the default beat, not one second. A timeout
    at or below the beat interval fails every attempt that outlives it with a
    heartbeat timeout, and :func:`task` rejects that pair at decoration. Taking
    it from the env would make every ``@task`` that inherits both defaults raise
    at import, so a typo in one deployment manifest would stop the worker
    booting rather than cost one config value.
    """
    return env_int(
        HEARTBEAT_TIMEOUT_ENV, 60, minimum=_DEFAULT_AUTO_HEARTBEAT_SECONDS + 1
    )


def _load_default_timeout_seconds() -> int:
    """Read the fleet-wide ``start_to_close`` default. Warns and uses 24 h when unusable.

    Zero or negative would make every inheriting ``@task`` raise at decoration
    (see :func:`_load_default_heartbeat_timeout_seconds` for why that is the
    wrong place to find out), so the reader rejects it first.
    """
    return env_int(
        START_TO_CLOSE_TIMEOUT_ENV, _START_TO_CLOSE_BACKSTOP_SECONDS, minimum=1
    )


_DEFAULT_HEARTBEAT_TIMEOUT_SECONDS: int = _load_default_heartbeat_timeout_seconds()
_DEFAULT_TIMEOUT_SECONDS: int = _load_default_timeout_seconds()


def _validate_timing_declaration(
    timeout_seconds: int,
    heartbeat_timeout_seconds: int | None,
    auto_heartbeat_seconds: int | None,
    retry_max_attempts: int,
    retry_attempts_source: str = "retry_max_attempts",
) -> None:
    """Reject resolved timing values that can never work.

    Each check names a failure that otherwise surfaces only in a production run:

    * ``timeout_seconds <= 0``: not a bound on an attempt. Temporal reads a
      zero timeout as "unset", and a negative one is not a duration.
    * ``heartbeat_timeout_seconds <= 0``: every attempt fails its heartbeat
      check at once. ``None`` disables heartbeating and is allowed.
    * ``auto_heartbeat_seconds <= 0``: the beat loop waits zero seconds between
      beats, so it spins on the activity's event loop for the whole attempt.
      ``None`` disables auto-heartbeating and is allowed.
    * ``auto_heartbeat_seconds >= heartbeat_timeout_seconds``: the beat never
      arrives inside the window, so every attempt that outlives the timeout
      fails with a heartbeat timeout and burns its retries.
    * ``retry_max_attempts < 0``: not a retry count. ``0`` is Temporal's
      "unlimited" and is allowed. This is the *active* attempt count: a
      supplied ``retry_policy``'s ``max_attempts`` when there is one, which
      ``retry_attempts_source`` names in the message.

    Raises:
        TaskDeclarationError: On the first unusable value. Raised at decoration,
            like the watchdog checks: an app's own source is where these values
            come from (the env defaults are floored by their readers).
    """
    if not timeout_seconds > 0:
        raise TaskDeclarationError(
            message=f"timeout_seconds={timeout_seconds!r} must be a positive number "
            "of seconds. Omit it to take the 24 h backstop; a zero or negative "
            "start_to_close bound does not bound an attempt."
        )
    if heartbeat_timeout_seconds is not None and not heartbeat_timeout_seconds > 0:
        raise TaskDeclarationError(
            message=f"heartbeat_timeout_seconds={heartbeat_timeout_seconds!r} must be "
            "a positive number of seconds. Pass None to disable heartbeating; a "
            "zero or negative window fails every attempt on its first check."
        )
    if auto_heartbeat_seconds is not None and not auto_heartbeat_seconds > 0:
        raise TaskDeclarationError(
            message=f"auto_heartbeat_seconds={auto_heartbeat_seconds!r} must be a "
            "positive number of seconds. Pass None to disable auto-heartbeating; "
            "a zero or negative interval turns the beat into a busy loop on the "
            "activity's event loop."
        )
    if (
        auto_heartbeat_seconds is not None
        and heartbeat_timeout_seconds is not None
        and auto_heartbeat_seconds >= heartbeat_timeout_seconds
    ):
        raise TaskDeclarationError(
            message=f"auto_heartbeat_seconds={auto_heartbeat_seconds!r} must be less "
            f"than heartbeat_timeout_seconds={heartbeat_timeout_seconds!r}. A beat "
            "that does not land inside the heartbeat window fails every attempt "
            "that outlives it with a heartbeat timeout. Keep the beat at about a "
            "sixth of the timeout (the defaults are 10 s and 60 s)."
        )
    if retry_max_attempts < 0:
        raise TaskDeclarationError(
            message=f"{retry_attempts_source}={retry_max_attempts!r} must be zero or more. "
            "Use 1 for a single attempt with no retries; 0 means unlimited "
            "attempts, as in Temporal's RetryPolicy."
        )


def _validate_watchdog_declaration(
    progress_watchdog: "ProgressWatchdogMode | str | None",
    max_no_progress_seconds: float | None,
) -> "tuple[ProgressWatchdogMode | None, float | None]":
    """Validate an explicitly declared watchdog mode and allowance.

    Only reached when the author passed one, which is what lets this module stay
    free of an ``application_sdk.execution`` import at module scope: ``app/``
    sits *below* ``execution/`` in the import graph (``execution/__init__`` →
    ``_temporal`` → ``app.registry`` → ``app.base`` → this module), so importing
    the enum eagerly here deadlocks the very first import of the SDK. Undeclared
    tasks carry ``None`` all the way to the activity, which resolves the
    fleet-wide default in a layer that *can* see the enum — see
    :func:`~application_sdk.execution.progress.resolve_watchdog_mode`.

    Args:
        progress_watchdog: The declared mode — a :class:`ProgressWatchdogMode`,
            or one of its string values.
        max_no_progress_seconds: The declared allowance in seconds.

    Returns:
        The pair, with the mode coerced to a :class:`ProgressWatchdogMode`.

    Raises:
        TaskDeclarationError: If either value is unusable. Raised at *decoration*
            time rather than swallowed, unlike the env-var readers next door: a
            typo in one deployment manifest must not stop a worker booting, but
            a typo in an app's own source is a bug its author should see at
            import.
    """
    from application_sdk.execution.progress import (  # noqa: PLC0415 — app/ cannot import execution/ at module scope; see the docstring
        ProgressWatchdogMode,
    )

    mode: ProgressWatchdogMode | None = None
    if progress_watchdog is not None:
        try:
            mode = ProgressWatchdogMode(progress_watchdog)
        except ValueError:
            raise TaskDeclarationError(
                message=f"progress_watchdog={progress_watchdog!r} is not a valid mode. "
                f"Use one of {', '.join(repr(m.value) for m in ProgressWatchdogMode)} "
                "(or the ProgressWatchdogMode enum). Omit it to inherit the "
                "fleet-wide default from ATLAN_PROGRESS_WATCHDOG."
            ) from None

    budget: float | None = None
    if max_no_progress_seconds is not None:

        def _reject_allowance() -> NoReturn:
            """Both ways an allowance can be unusable get the same message.

            A closure rather than a pre-built exception so each raise carries
            the traceback of the check that failed, and rather than
            a NaN sentinel threaded to a later branch because a non-numeric
            allowance should visibly raise where it is detected.
            """
            raise TaskDeclarationError(
                message=f"max_no_progress_seconds={max_no_progress_seconds!r} must be a "
                "finite positive number of seconds. A zero or negative allowance "
                "makes every attempt stall on its first watchdog tick; pass "
                "progress_watchdog='off' to disable the watchdog deliberately, or "
                "omit this to inherit the fleet-wide allowance."
            ) from None

        try:
            budget = float(max_no_progress_seconds)
        except (TypeError, ValueError):
            _reject_allowance()
        if not math.isfinite(budget) or budget <= 0:
            _reject_allowance()

    return mode, budget


def _load_default_schedule_to_close_seconds() -> int | None:
    """Read the fleet-wide total-time ceiling. ``None`` when unset or unusable.

    ``0`` reads as unset, so a deployment can clear an inherited value the same
    way it sets one. Never raises, and never lets a bad value reach a
    decoration: a negative ceiling would make every ``@task`` in the process
    raise at import, so a typo in one deployment manifest would stop the worker
    booting rather than cost one config value.
    """
    raw = env_int("ATLAN_SCHEDULE_TO_CLOSE_TIMEOUT_SECONDS", 0)
    if raw > 0:
        return raw
    if raw < 0:
        logger.warning(
            "Ignoring ATLAN_SCHEDULE_TO_CLOSE_TIMEOUT_SECONDS=%d: a total-time "
            "ceiling must be positive. Leaving the retry product unbounded "
            "(start_to_close bounds one attempt, the retry policy multiplies it)",
            raw,
        )
    return None


#: The fleet-wide ceiling on a task's *total* time across every retry (ADR-0018
#: → *Bounding total time*). ``None`` — the SDK default — leaves the retry
#: product unbounded, exactly as before this knob existed: ``start_to_close``
#: bounds one attempt and the retry policy multiplies it.
#:
#: An env var first and a decorator argument second, on purpose. ADR-0018's
#: accepted position is to *start* unbounded and size the ceiling from warn-mode
#: data rather than guess it up front; making the fleet-wide decision an env var
#: is what keeps that decision a config change instead of a redesign.
_DEFAULT_SCHEDULE_TO_CLOSE_SECONDS: int | None = (
    _load_default_schedule_to_close_seconds()
)

# Type alias for methods with single Input param returning Output
TaskMethod = Callable[..., Any]


@dataclass(kw_only=True)
class UnresolvableTaskAnnotationsError(InvalidInputError):
    """Task has string annotations that cannot be resolved at decoration time."""

    code: ClassVar[str] = "INVALID_INPUT_TASK_UNRESOLVABLE_ANNOTATIONS"
    field: str | None = "annotations"


@dataclass(kw_only=True)
class TaskContractError(_LegacyErrorCodeMixin, InvalidInputError):
    """Deprecated: use ``application_sdk.app.task.TaskDeclarationError`` — removed in v4.0."""

    code: ClassVar[str] = "INVALID_INPUT_TASK_CONTRACT"

    def __init__(self, message: str, *, error_code: ErrorCode | None = None) -> None:
        warnings.warn(
            "TaskContractError is deprecated; use application_sdk.app.task.TaskDeclarationError "
            "— will be removed in v4.0",
            DeprecationWarning,
            stacklevel=2,
        )
        InvalidInputError.__init__(self, message=message)
        self._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class TaskDeclarationError(TaskContractError):
    """A ``@task`` method or its decorator arguments break the task contract.

    Raised at decoration or class-definition time.
    It subclasses the deprecated ``TaskContractError`` only until v4.0, so
    ``except TaskContractError:`` clauses keep matching what the SDK raises;
    constructing it does not warn. v4.0 deletes ``TaskContractError`` and
    re-bases this class onto ``InvalidInputError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_TASK_CONTRACT"


@dataclass
class TaskMetadata:
    """Metadata about a registered task.

    Tasks are private to their parent App and become
    Temporal activities with simple names (just the task name).
    """

    name: str
    """Name of the task (method name by default)."""

    func: Callable[..., Any]
    """The original function/method."""

    input_type: type[Input]
    """The Input model type for this task."""

    output_type: type[Output]
    """The Output model type for this task."""

    app_name: str = ""
    """Parent app name (set by @app decorator)."""

    description: str = ""
    """Human-readable description."""

    timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS
    """Default timeout for this task. Defaults to ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS
    env var, or 86400s (24 hours) if unset.

    A **backstop**, not a duration budget (ADR-0018): the last-resort bound on an
    attempt that the stall watchdog should already have caught. Do not tune it —
    the question it asks scales with tenant size, which is what made it
    unguessable. To bound a wedge in *minutes* rather than at the backstop,
    declare holds and set :attr:`progress_watchdog` to ``enforce``.

    Bounds ONE attempt. The retry policy multiplies it — see
    :attr:`schedule_to_close_seconds` for the ceiling on the product."""

    schedule_to_close_seconds: int | None = _DEFAULT_SCHEDULE_TO_CLOSE_SECONDS
    """Ceiling on this task's total time across every retry, in seconds.

    ``None`` leaves the retry product unbounded: ``max_attempts ×
    timeout_seconds`` is the real worst case. Defaults to
    ATLAN_SCHEDULE_TO_CLOSE_TIMEOUT_SECONDS, and to ``None`` when that env var is
    unset or ``0``.

    Resolved against :attr:`timeout_seconds` by
    :func:`~application_sdk.execution.retry.resolve_activity_time_bounds`, which
    both dispatch paths share."""

    pool: str | None = None
    """Logical worker-pool name for this task.
    When set, the framework routes this activity to the task queue registered
    for that pool via ``ATLAN_POOL_<POOL>_QUEUE``. Tasks without a pool run
    on the workflow's own task queue (default behavior). Must match a key
    declared in the app's pkl contract ``pools { ["name"] = new Pool { … } }``
    after the first one: the first key is the main worker, which polls the
    base queue. A pool routed by a non-empty ``ATLAN_POOL_<POOL>_QUEUE``
    override in the main worker's env to a queue the app deploys a worker
    for needs no key. Nothing
    checks this at runtime; conformance rule K032 (TaskPoolNotDeployed)
    checks it at build time.
    """

    retry_policy: "RetryPolicy | None" = field(default=None, compare=False)
    """Full retry policy for this task. When provided, the activity is
    dispatched with it as-is and the three ``retry_*`` scalars below are never
    read; ``@task`` warns when both are passed (an error from v4.0.0)."""

    retry_max_attempts: int = 3
    """Maximum retry attempts for this task. Ignored when retry_policy is set."""

    retry_initial_interval_seconds: int = 1
    """Delay before the first retry, in seconds. Subsequent delays grow from
    here by the backoff coefficient, so this — not
    :attr:`retry_max_interval_seconds` — is what decides how wide a window a
    small attempt budget actually spans. At the 1-second default a task with
    three attempts has retried and given up within about three seconds, which
    is shorter than most dependency blips it will meet. Default: 1 second
    (Temporal's own). Ignored when retry_policy is set."""

    retry_max_interval_seconds: int = 30
    """Maximum interval between retries in seconds. Caps exponential backoff
    to prevent very long waits between retries. Default: 30 seconds.
    Ignored when retry_policy is set."""

    heartbeat_timeout_seconds: int | None = _DEFAULT_HEARTBEAT_TIMEOUT_SECONDS
    """Heartbeat timeout in seconds. If no heartbeat is received within this
    window, Temporal will consider the activity dead and restart it.
    Set to None to disable heartbeating entirely (legacy behavior).
    Defaults to ATLAN_HEARTBEAT_TIMEOUT_SECONDS env var, or 60 seconds if unset."""

    auto_heartbeat_seconds: int | None = 10
    """Auto-heartbeat interval in seconds. The framework will automatically
    send heartbeats at this interval in a background task.
    Set to None to disable auto-heartbeating (use manual heartbeats only).
    Should be less than heartbeat_timeout_seconds (recommended: 1/6 of timeout).
    Default: 10 seconds."""

    progress_watchdog: "ProgressWatchdogMode | None" = None
    """How the stall watchdog reacts to a no-progress gap on this task.

    ``None`` — the default — means *this task declares nothing*, and the
    fleet-wide default applies: ``warn`` unless ``ATLAN_PROGRESS_WATCHDOG`` says
    otherwise. It is deliberately not ``ProgressWatchdogMode.WARN`` here: the
    absence of a declaration and a declaration of ``warn`` are different facts,
    and only the first one follows an operator turning the fleet ``off``.

    Resolved against the process-wide setting by
    :func:`~application_sdk.execution.progress.resolve_watchdog_mode` in the
    activity, which is the layer that runs the watchdog and therefore the layer
    whose env the kill-switch has to read."""

    max_no_progress_seconds: float | None = None
    """How long this task may go without an observable progress signal, in seconds.

    ``None`` inherits the fleet-wide allowance (``ATLAN_MAX_NO_PROGRESS_SECONDS``,
    900s by default). Roughly app-independent on purpose: it answers *"how long
    may this attempt be silent?"*, not *"how much data does this tenant have?"* —
    so a task that legitimately goes quiet for a long time wants a hold at that
    call site (:func:`~application_sdk.execution.progress.holding_progress`),
    not a bigger number here."""


def _validate_task_signature(
    fn: Callable[..., Any],
) -> tuple[type[Input], type[Output]]:
    """Validate and extract Input/Output types from a task method.

    Thin caller of :func:`~application_sdk.app._signature_validation.validate_contract_signature`,
    the single-model contract check shared with ``@entrypoint``.

    Raises:
        TaskDeclarationError: If the method is not ``async def`` or the
            signature is invalid.
    """
    return validate_contract_signature(
        fn,
        kind="Task",
        declaration_error=TaskDeclarationError,
        unresolvable_error=UnresolvableTaskAnnotationsError,
    )


def _warn_retry_overrides_ignored(task_name: str | None, overrides: list[str]) -> None:
    """Complain that ``retry_policy`` makes the named retry arguments dead.

    The activity wrapper dispatches ``retry_policy`` as-is and never reads the
    three scalar arguments when one is set, so an author who passes both loses
    the scalars without a word. A ``DeprecationWarning`` (so ``-W error`` and
    test suites catch it) plus a logged WARNING (so a worker's log shows it)
    today; a :class:`TaskDeclarationError` in v4.0.0.
    """
    where = f"@task(name={task_name!r})" if task_name else "@task"
    ignored = ", ".join(overrides)
    # stacklevel=3: this helper, then task(), then the decorator line.
    _deprecation.warn_deprecated(
        f"{where} with retry_policy and {ignored}",
        "the matching RetryPolicy field (max_attempts, initial_interval, max_interval)",
        "4.0.0",
        note=f"retry_policy alone sets the task's retries, so {ignored} is "
        "ignored; from v4.0.0 passing both raises TaskDeclarationError",
        stacklevel=3,
    )
    logger.warning(
        "%s: retry_policy alone sets the task's retries, so these arguments "
        "are ignored: %s. Put the values on the RetryPolicy (max_attempts, "
        "initial_interval, max_interval) and drop the arguments; passing both "
        "raises TaskDeclarationError from v4.0.0",
        where,
        ignored,
    )


@overload
def task(func: F) -> F: ...


@overload
def task(
    func: None = None,
    *,
    name: str | None = None,
    description: str = "",
    timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS,
    schedule_to_close_seconds: int | None | object = _USE_DEFAULT,
    retry_policy: "RetryPolicy | None" = None,
    retry_max_attempts: int = 3,
    retry_initial_interval_seconds: int = 1,
    retry_max_interval_seconds: int = 30,
    heartbeat_timeout_seconds: int | None | object = _USE_DEFAULT,
    auto_heartbeat_seconds: int | None | object = _USE_DEFAULT,
    pool: str | None = None,
    progress_watchdog: "ProgressWatchdogMode | str | None" = None,
    max_no_progress_seconds: float | None = None,
) -> Callable[[F], F]: ...


def task(
    func: F | None = None,
    *,
    name: str | None = None,
    description: str = "",
    timeout_seconds: int | object = _USE_DEFAULT,
    schedule_to_close_seconds: int | None | object = _USE_DEFAULT,
    retry_policy: "RetryPolicy | None" = None,
    retry_max_attempts: int | object = _USE_DEFAULT,
    retry_initial_interval_seconds: int | object = _USE_DEFAULT,
    retry_max_interval_seconds: int | object = _USE_DEFAULT,
    heartbeat_timeout_seconds: int | None | object = _USE_DEFAULT,
    auto_heartbeat_seconds: int | None | object = _USE_DEFAULT,
    pool: str | None = None,
    progress_watchdog: "ProgressWatchdogMode | str | None" = None,
    max_no_progress_seconds: float | None = None,
) -> F | Callable[[F], F]:
    """Decorator to mark a method as a task (Temporal activity).

    Tasks follow the single-model contract pattern (like Apps):
    - Exactly one Input parameter (a pydantic model extending Input)
    - Exactly one Output return type (a pydantic model extending Output)

    This ensures type safety, proper serialization, and backwards compatibility.

    Tasks are PRIVATE to the app and cannot be called from other apps.
    They are only callable via `self.task_name()` within the app's methods.

    Each task becomes a distinct named Temporal activity for observability.

    Heartbeating:
        Tasks support heartbeating for long-running operations. By default,
        the framework sends heartbeats every 10 seconds, and Temporal will
        restart the activity if no heartbeat is received for 60 seconds.

        IMPORTANT: Auto-heartbeats only work when the event loop yields.
        For blocking operations (requests.get, file I/O, pandas operations),
        use self.task_context.run_in_thread() to keep heartbeats alive.

    Example::

        class FetchInput(Input):
            endpoint: str
            timeout: int = 30

        class FetchOutput(Output):
            data: dict[str, Any]
            status_code: int

        class MyPipeline(App):

            @task
            async def read_from_api(self, input: FetchInput) -> FetchOutput:
                '''Fetch data from external API.'''
                response = await http_client.get(input.endpoint)
                return FetchOutput(data=response.json(), status_code=response.status)

            @task(timeout_seconds=1800)  # 30 min timeout, uses default heartbeat
            async def write_to_database(self, input: WriteInput) -> WriteOutput:
                '''Write records to database.'''
                count = await db.bulk_insert(input.records)
                return WriteOutput(count=count)

            async def run(self, input: PipelineInput) -> PipelineOutput:
                fetch_result = await self.read_from_api(
                    FetchInput(endpoint=input.endpoint)
                )
                return PipelineOutput(count=fetch_result.status_code)

    Args:
        func: The function to decorate (when used without parentheses).
        name: Override the task name (defaults to function name).
        description: Human-readable description.
        timeout_seconds: Activity ``start_to_close`` bound in seconds — the
            **backstop** on one attempt, which the retry policy then multiplies.
            Defaults to ``ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS`` env var, or
            86400 s (24 h) if unset. Explicit values take precedence over the
            env var, but ADR-0018's position is that this is no longer a number
            worth tuning: a wedged-but-alive attempt is caught by the stall
            watchdog in minutes, and a legitimately long one should not die at a
            guessed ceiling.
        schedule_to_close_seconds: Ceiling on the task's **total** time across
            every attempt, in seconds. ``None`` — the default — leaves the retry
            product unbounded, so the real worst case is
            ``retry_max_attempts × timeout_seconds``; see
            :func:`~application_sdk.execution.retry.retry_product_seconds` to
            declare exactly that product, and ``retry_max_attempts=1`` to bound
            a backstop-class task by dropping retries instead. A ceiling below
            ``timeout_seconds`` caps one attempt too, so declaring only a total
            works while inheriting a generous per-attempt backstop. Defaults to
            ``ATLAN_SCHEDULE_TO_CLOSE_TIMEOUT_SECONDS`` when that env var is set
            to a positive value; passing ``None`` explicitly opts this task out
            of that fleet-wide ceiling.
        retry_policy: Full retry policy. When provided, it replaces
            retry_max_attempts, retry_initial_interval_seconds and
            retry_max_interval_seconds: put those settings on the policy
            instead. Passing any of the three alongside ``retry_policy`` warns
            at decoration today and raises :class:`TaskDeclarationError` from
            v4.0.0.
        retry_max_attempts: Maximum retry attempts (default 3). ``0`` means
            unlimited, as in Temporal's ``RetryPolicy``; negative is rejected.
            Not allowed together with retry_policy.
        retry_initial_interval_seconds: Delay before the first retry, in seconds
            (default 1). Later delays grow from it by the backoff coefficient,
            so this is the knob that widens the window a small attempt budget
            spans — raise it when the task's dependency fails for tens of
            seconds at a time. Not allowed together with retry_policy.
        retry_max_interval_seconds: Maximum interval between retries in seconds.
            Caps exponential backoff to prevent very long waits. Default: 30 seconds.
            Not allowed together with retry_policy.
        heartbeat_timeout_seconds: Heartbeat timeout in seconds — if no heartbeat
            is received within this window, Temporal restarts the activity. Set to
            None to disable heartbeating entirely. Defaults to
            ``ATLAN_HEARTBEAT_TIMEOUT_SECONDS`` env var, or 60 s if unset.
            Explicit values take precedence over the env var. Must be positive,
            and greater than ``auto_heartbeat_seconds`` when both are set.
        auto_heartbeat_seconds: Auto-heartbeat interval - framework sends
            heartbeats at this rate in a background task. Set to None to disable
            auto-heartbeating (manual only). Default: 10 seconds (~1/6 of timeout).
            Must be positive, and less than ``heartbeat_timeout_seconds``.
        pool: Logical worker-pool name for this task. When set, the framework
            routes this activity to the task queue registered for that pool via
            ``ATLAN_POOL_<POOL>_QUEUE``. Must match a key in the app's pkl
            contract ``pools { … }`` other than the first (the main worker,
            which polls the base queue), unless a non-empty
            ``ATLAN_POOL_<POOL>_QUEUE`` in the main worker's env routes it to a queue the app
            deploys a worker for; conformance rule K032 checks this at build
            time, not this decorator. Must be a non-empty lowercase kebab-case
            string (e.g. ``"heavy"``, ``"cold-tier"``). The env-var key is
            derived by uppercasing the pool name and replacing hyphens with
            underscores (``"cold-tier"`` → ``ATLAN_POOL_COLD_TIER_QUEUE``), so
            mixed or upper case would create a lookup mismatch. Unset tasks run
            on the workflow's own task queue (default, backward-compatible
            behavior).
        progress_watchdog: How the stall watchdog reacts to a no-progress gap on
            this task — ``"off"``, ``"warn"`` or ``"enforce"``, or the
            :class:`~application_sdk.execution.progress.ProgressWatchdogMode`
            enum. ``None`` — the default — inherits the fleet-wide setting
            (``ATLAN_PROGRESS_WATCHDOG``, ``warn`` when unset). Declare
            ``"enforce"`` once this task's remaining gaps are inside declared
            holds or under budget, **verified against a large-tenant profile**:
            a small run hides the tail gaps, and a stall kill retries, so an
            under-instrumented task burns the same wasted work up to three times
            before failing.
        max_no_progress_seconds: How long this task may be silent before the
            watchdog calls it stalled. ``None`` inherits the fleet-wide
            allowance (``ATLAN_MAX_NO_PROGRESS_SECONDS``, 900 s when unset).
            This is not the beat interval (that is ``auto_heartbeat_seconds``,
            and it is unconditional) and not a duration budget — it measures the
            *gap* between progress signals, so a nine-hour task writing a batch
            every thirty seconds never approaches it. A single step that goes
            quiet for longer wants
            :func:`~application_sdk.execution.progress.holding_progress` at that
            call site, not a bigger number here.

    Returns:
        The decorated function with task metadata attached.

    Raises:
        TaskDeclarationError: If the method doesn't follow the contract pattern,
            or a timing value can never work (a non-positive timeout or beat,
            a beat at or above the heartbeat timeout, negative retry attempts).
    """
    if pool is not None:
        if not pool or not pool.strip():
            raise TaskDeclarationError(
                message="pool must not be empty or whitespace-only. "
                "Use a lowercase kebab-case string (e.g. 'heavy', 'cold-tier') "
                "matching a key in pools { ... } in your app contract."
            )
        if not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", pool):
            raise TaskDeclarationError(
                message=f"pool={pool!r} must be lowercase kebab-case "
                "(e.g. 'heavy', 'cold-tier'). "
                "Pool keys must match entries in pools { ... } in App.pkl; "
                "the ATLAN_POOL_<POOL>_QUEUE env-var key is derived by uppercasing "
                "the pool name, so mixed or upper case creates a lookup mismatch."
            )

    retry_overrides = [
        arg_name
        for arg_name, value in (
            ("retry_max_attempts", retry_max_attempts),
            ("retry_initial_interval_seconds", retry_initial_interval_seconds),
            ("retry_max_interval_seconds", retry_max_interval_seconds),
        )
        if value is not _USE_DEFAULT
    ]
    if retry_policy is not None and retry_overrides:
        _warn_retry_overrides_ignored(name, retry_overrides)
    resolved_retry_max_attempts: int = (
        3 if retry_max_attempts is _USE_DEFAULT else cast("int", retry_max_attempts)
    )
    resolved_retry_initial_interval: int = (
        1
        if retry_initial_interval_seconds is _USE_DEFAULT
        else cast("int", retry_initial_interval_seconds)
    )
    resolved_retry_max_interval: int = (
        30
        if retry_max_interval_seconds is _USE_DEFAULT
        else cast("int", retry_max_interval_seconds)
    )

    # Resolve sentinels at decoration time so test-side monkeypatching of
    # _DEFAULT_* constants takes effect on subsequent @task uses; env-var values
    # themselves are read once at module import via env_int().
    resolved_timeout: int = (
        _DEFAULT_TIMEOUT_SECONDS
        if timeout_seconds is _USE_DEFAULT
        else cast("int", timeout_seconds)
    )
    resolved_heartbeat_timeout: int | None = (
        _DEFAULT_HEARTBEAT_TIMEOUT_SECONDS
        if heartbeat_timeout_seconds is _USE_DEFAULT
        else cast("int | None", heartbeat_timeout_seconds)
    )
    resolved_auto_heartbeat: int | None = (
        _DEFAULT_AUTO_HEARTBEAT_SECONDS
        if auto_heartbeat_seconds is _USE_DEFAULT
        else cast("int | None", auto_heartbeat_seconds)
    )
    # A supplied policy replaces the scalar retry knobs, so its count is the
    # one Temporal will run and the one to check.
    _validate_timing_declaration(
        resolved_timeout,
        resolved_heartbeat_timeout,
        resolved_auto_heartbeat,
        (
            retry_policy.max_attempts
            if retry_policy is not None
            else resolved_retry_max_attempts
        ),
        (
            "retry_policy.max_attempts"
            if retry_policy is not None
            else "retry_max_attempts"
        ),
    )
    resolved_schedule_to_close: int | None = (
        _DEFAULT_SCHEDULE_TO_CLOSE_SECONDS
        if schedule_to_close_seconds is _USE_DEFAULT
        else cast("int | None", schedule_to_close_seconds)
    )
    if resolved_schedule_to_close is not None and resolved_schedule_to_close <= 0:
        raise TaskDeclarationError(
            message=f"schedule_to_close_seconds={resolved_schedule_to_close!r} must be a "
            "positive number of seconds. Pass None to leave the retry product "
            "unbounded (the default); a ceiling of zero would fail every attempt "
            "before it started."
        )

    # Only touched when the author declared one of the two, which keeps the
    # `application_sdk.execution` import out of the SDK's own import-time
    # decorations in `app/base.py` — see _validate_watchdog_declaration.
    resolved_watchdog: ProgressWatchdogMode | None = None
    resolved_no_progress: float | None = None
    if progress_watchdog is not None or max_no_progress_seconds is not None:
        resolved_watchdog, resolved_no_progress = _validate_watchdog_declaration(
            progress_watchdog, max_no_progress_seconds
        )

    def decorator(fn: F) -> F:
        task_name = name or getattr(fn, "__name__", repr(fn))

        # Validate signature and extract types
        input_type, output_type = _validate_task_signature(fn)

        # Store metadata on the function
        fn._task_metadata = TaskMetadata(  # pyright: ignore[reportFunctionMemberAccess]
            name=task_name,
            func=fn,
            input_type=input_type,
            output_type=output_type,
            app_name="",  # Will be set by App registration
            description=description or fn.__doc__ or "",
            timeout_seconds=resolved_timeout,
            schedule_to_close_seconds=resolved_schedule_to_close,
            pool=pool,
            retry_policy=retry_policy,
            retry_max_attempts=resolved_retry_max_attempts,
            retry_initial_interval_seconds=resolved_retry_initial_interval,
            retry_max_interval_seconds=resolved_retry_max_interval,
            heartbeat_timeout_seconds=resolved_heartbeat_timeout,
            auto_heartbeat_seconds=resolved_auto_heartbeat,
            progress_watchdog=resolved_watchdog,
            max_no_progress_seconds=resolved_no_progress,
        )

        return fn

    # Support both @task and @task() syntax
    if func is not None:
        return decorator(func)
    return decorator


def is_task(obj: object) -> bool:
    """Check if an object is decorated with @task."""
    return hasattr(obj, "_task_metadata")


def get_task_metadata(obj: object) -> TaskMetadata | None:
    """Get task metadata from a decorated function."""
    return getattr(obj, "_task_metadata", None)


#: The AAF-* constants this module imported before FND-4299, kept importable
#: from here with a warning until v4.0.0. Literal per entry: the surface gate
#: and gen-deprecations read this table statically.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "CONTRACT_VALIDATION": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
}

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=lambda name: getattr(_legacy_codes, name),
)
