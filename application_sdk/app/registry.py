"""App and Task discovery and registration."""

import os
import types
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from packaging.version import InvalidVersion, Version
from typing_extensions import deprecated

from application_sdk import _deprecation

if TYPE_CHECKING:
    from application_sdk.app.base import App
    from application_sdk.app.entrypoint import EntryPointMetadata
    from application_sdk.app.task import TaskMetadata
    from application_sdk.contracts.base import Input, Output


from application_sdk.app.entrypoint import build_workflow_type_index
from application_sdk.common.task_queue import task_queue_from_env
from application_sdk.contracts.base import validate_is_contract
from application_sdk.errors import _legacy_codes
from application_sdk.errors._legacy_codes import ErrorCode
from application_sdk.errors.base import _LegacyErrorCodeMixin
from application_sdk.errors.leaves import InvalidInputError

__all__ = [
    "AppAlreadyRegisteredError",
    "AppMetadata",
    "AppNotFoundError",
    "AppNotRegisteredError",
    "AppRegistry",
    "AppVersionAlreadyRegisteredError",
    "get_activity_name",
    "resolve_pool_queue",
    "TaskNotFoundError",
    "TaskNotRegisteredError",
    "TaskRegistry",
]


#: SDK-internal: the registered name of the App whose task the current activity
#: runs. Set by the task wrapper (``create_activity_from_task``) and scoped to
#: the activity by ``OutputActivityInboundInterceptor``, so every run-scoped
#: path built in the activity (``build_output_path``, ``run_temp_dir``) resolves
#: to the App that owns the run, without the name being threaded through public
#: signatures. Empty outside an activity (workflow code, the handler, tests).
_running_app_name: ContextVar[str] = ContextVar("running_app_name", default="")


@dataclass(frozen=True)
class AppMetadata:
    """Metadata about a registered App."""

    name: str
    version: str
    app_cls: "type[App]"
    input_type: "type[Input]"
    output_type: "type[Output]"
    module_path: str = ""
    class_name: str = ""
    description: str = ""
    tags: dict[str, str] = field(default_factory=dict)
    passthrough_modules: frozenset[str] = field(default_factory=frozenset)
    entry_points: "Mapping[str, EntryPointMetadata]" = field(default_factory=dict)
    legacy_workflow_types: Mapping[str, str] = field(default_factory=dict)
    """Inbound-only Temporal type aliases declared on the App class itself:
    ``{alias: entry-point name}``. Validated wholesale by
    :func:`~application_sdk.app.entrypoint.build_workflow_type_index`."""
    deprecated: bool = False
    deprecation_message: str | None = None
    workflow_types: "Mapping[str, EntryPointMetadata]" = field(
        default_factory=dict, init=False
    )
    """Every Temporal workflow type this app registers — each entry point's
    canonical type plus the app's declared ``legacy_workflow_types`` aliases —
    mapped to its entry point. Derived — the worker registers these keys and
    result-type resolution reads them back, so registration and resolution
    cannot drift."""

    def __post_init__(self) -> None:
        # Freeze the mappings so callers cannot mutate them post-construction.
        # frozen=True prevents direct assignment; object.__setattr__ bypasses that.
        object.__setattr__(
            self, "entry_points", types.MappingProxyType(self.entry_points)
        )
        # Validates the declaration wholesale (container, entries, collisions).
        index = build_workflow_type_index(
            self.name, self.entry_points, self.legacy_workflow_types
        )
        object.__setattr__(
            self,
            "legacy_workflow_types",
            types.MappingProxyType(dict(self.legacy_workflow_types or {})),
        )
        object.__setattr__(self, "workflow_types", types.MappingProxyType(index))

    @property
    def qualified_name(self) -> str:
        """Fully qualified name including version."""
        return f"{self.name}@{self.version}"


@dataclass(kw_only=True)
class AppNotFoundError(_LegacyErrorCodeMixin, InvalidInputError):
    """Deprecated: use ``application_sdk.app.registry.AppNotRegisteredError`` — removed in v4.0."""

    code: ClassVar[str] = "INVALID_INPUT_APP_NOT_FOUND"
    name: str | None = None
    version: str | None = None

    def __init__(
        self,
        name: str,
        version: str | None = None,
        *,
        error_code: ErrorCode | None = None,
    ) -> None:
        _deprecation.warn_deprecated(
            "AppNotFoundError",
            "application_sdk.app.registry.AppNotRegisteredError",
            "4.0.0",
        )
        msg = (
            f"App '{name}' version '{version}' not found"
            if version
            else f"App '{name}' not found"
        )
        InvalidInputError.__init__(self, message=msg)
        self.name = name
        self.version = version
        self._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class AppNotRegisteredError(AppNotFoundError):
    """No app (or no such version of it) is registered under the requested name.

    It subclasses the deprecated ``AppNotFoundError`` only until v4.0, so
    ``except AppNotFoundError:`` clauses keep matching what the SDK raises;
    constructing it does not warn. v4.0 deletes ``AppNotFoundError`` and
    re-bases this class onto ``InvalidInputError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_APP_NOT_FOUND"
    name: str | None = None
    version: str | None = None


def _app_not_registered(name: str, version: str | None = None) -> AppNotRegisteredError:
    """Build the error for a registry miss, with the message the SDK has always used."""
    message = (
        f"App '{name}' version '{version}' not found"
        if version
        else f"App '{name}' not found"
    )
    return AppNotRegisteredError(message=message, name=name, version=version)


@dataclass(kw_only=True)
class AppAlreadyRegisteredError(_LegacyErrorCodeMixin, InvalidInputError):
    """Deprecated: use ``application_sdk.app.registry.AppVersionAlreadyRegisteredError`` — removed in v4.0."""

    code: ClassVar[str] = "INVALID_INPUT_APP_ALREADY_REGISTERED"
    name: str | None = None
    version: str | None = None

    def __init__(
        self, name: str, version: str, *, error_code: ErrorCode | None = None
    ) -> None:
        _deprecation.warn_deprecated(
            "AppAlreadyRegisteredError",
            "application_sdk.app.registry.AppVersionAlreadyRegisteredError",
            "4.0.0",
        )
        InvalidInputError.__init__(
            self, message=f"App '{name}' version '{version}' is already registered"
        )
        self.name = name
        self.version = version
        self._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class AppVersionAlreadyRegisteredError(AppAlreadyRegisteredError):
    """The app name and version are already registered and override was not requested.

    It subclasses the deprecated ``AppAlreadyRegisteredError`` only until v4.0, so
    ``except AppAlreadyRegisteredError:`` clauses keep matching what the SDK raises;
    constructing it does not warn. v4.0 deletes ``AppAlreadyRegisteredError`` and
    re-bases this class onto ``InvalidInputError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_APP_ALREADY_REGISTERED"
    name: str | None = None
    version: str | None = None


def _version_order(version: str) -> tuple[bool, Version | str]:
    """Sort key for app versions; one that is not a valid version sorts first."""
    try:
        return True, Version(version)
    except InvalidVersion:
        return False, version


class AppRegistry:
    """Registry for App discovery and registration.

    The registry is a singleton that holds all registered Apps.
    Apps are registered via the App base class __init_subclass__.
    """

    _instance: "AppRegistry | None" = None
    _apps: dict[str, dict[str, AppMetadata]]  # name -> version -> metadata

    def __new__(cls) -> "AppRegistry":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._apps = {}
        return cls._instance

    @classmethod
    def get_instance(cls) -> "AppRegistry":
        """Get the singleton registry instance."""
        return cls()

    @classmethod
    def reset(cls) -> None:
        """Reset the registry (primarily for testing)."""
        if cls._instance is not None:
            cls._instance._apps = {}

    def register(
        self,
        name: str,
        version: str,
        app_cls: type,
        input_type: type,
        output_type: type,
        *,
        description: str = "",
        tags: dict[str, str] | None = None,
        passthrough_modules: set[str] | None = None,
        entry_points: "dict[str, EntryPointMetadata] | None" = None,
        legacy_workflow_types: Mapping[str, str] | None = None,
        allow_override: bool = False,
    ) -> AppMetadata:
        """Register an App.

        Args:
            name: Unique name for the App.
            version: Semantic version string.
            app_cls: The App class.
            input_type: The input dataclass type.
            output_type: The output dataclass type.
            description: Human-readable description.
            tags: Optional tags for categorization.
            passthrough_modules: Modules to pass through sandbox for this App.
            entry_points: Entry point metadata keyed by entry point name.
            legacy_workflow_types: Inbound-only Temporal type aliases
                (``{alias: entry-point name}``).
            allow_override: If True, allow re-registration (for testing).

        Returns:
            The registered AppMetadata.

        Raises:
            AppVersionAlreadyRegisteredError: If App already registered and not overriding.
            ContractDeclarationError: If input/output types are not dataclasses.
        """
        validate_is_contract(input_type, f"Input type for App '{name}'")
        validate_is_contract(output_type, f"Output type for App '{name}'")

        if name not in self._apps:
            self._apps[name] = {}

        if version in self._apps[name] and not allow_override:
            raise AppVersionAlreadyRegisteredError(
                message=f"App '{name}' version '{version}' is already registered",
                name=name,
                version=version,
            )

        metadata = AppMetadata(
            name=name,
            version=version,
            app_cls=app_cls,
            input_type=input_type,
            output_type=output_type,
            module_path=app_cls.__module__,
            class_name=app_cls.__name__,
            description=description,
            tags=tags or {},
            passthrough_modules=frozenset(passthrough_modules or set()),
            entry_points=entry_points or {},
            legacy_workflow_types=(
                legacy_workflow_types if legacy_workflow_types is not None else {}
            ),
        )

        self._apps[name][version] = metadata
        return metadata

    def get(self, name: str, version: str | None = None) -> AppMetadata:
        """Get an App by name and optionally version.

        Args:
            name: App name.
            version: Specific version, or None for latest.

        Returns:
            The AppMetadata.

        Raises:
            AppNotRegisteredError: If App not found.
        """
        if name not in self._apps:
            raise _app_not_registered(name, version)

        versions = self._apps[name]
        if not versions:
            raise _app_not_registered(name, version)

        if version is not None:
            if version not in versions:
                raise _app_not_registered(name, version)
            return versions[version]

        return versions[max(versions, key=_version_order)]

    @deprecated(
        "AppRegistry.get_all_versions is deprecated; use AppRegistry.get(name, "
        "version) for a known version or AppRegistry.get(name) for the latest. "
        "No replacement enumerates every version, and it has no caller in the "
        "SDK. Will be removed in v4.0.0."
    )
    def get_all_versions(self, name: str) -> list[AppMetadata]:
        """Get all versions of an App.

        .. deprecated:: 3.59
            Use :meth:`get` with a version, or without one for the latest.
            Nothing replaces enumerating every version. Will be removed in
            v4.0.0.

        Args:
            name: App name.

        Returns:
            List of AppMetadata for all versions.

        Raises:
            AppNotRegisteredError: If App not found.
        """
        if name not in self._apps:
            raise _app_not_registered(name)

        return list(self._apps[name].values())

    def list_apps(self) -> list[str]:
        """List all registered App names."""
        return list(self._apps.keys())

    @classmethod
    def resolve_running_app_name(cls, prefer: str = "") -> str:
        """Return the best-available app name for path construction.

        Resolution order:
        1. ``prefer`` — caller-supplied name (e.g. ``self._app_name`` from an
           ``App`` instance that already owns its registered identity).
        2. The App whose task the current activity runs, as the task wrapper
           recorded it in ``_running_app_name``.
        3. Registry — when exactly one app is registered, its name is
           unambiguous and more reliable than an env var.
        4. ``APPLICATION_NAME`` env var (``ATLAN_APPLICATION_NAME``) — last
           resort; defaults to ``"default"`` when unset.

        Args:
            prefer: Optional explicit name to return immediately if non-empty.

        Returns:
            The resolved app name, never empty.
        """
        if prefer:
            return prefer
        running = _running_app_name.get()
        if running:
            return running
        apps = cls.get_instance().list_apps()
        if len(apps) == 1:
            return apps[0]
        from application_sdk.constants import APPLICATION_NAME  # noqa: PLC0415

        return APPLICATION_NAME

    def list_all(self) -> list[AppMetadata]:
        """List all registered Apps (all versions)."""
        result: list[AppMetadata] = []
        for versions in self._apps.values():
            result.extend(versions.values())
        return result

    def get_all_passthrough_modules(self) -> frozenset[str]:
        """Get all passthrough modules from all registered Apps.

        Returns:
            Combined set of all passthrough modules.
        """
        result: set[str] = set()
        for versions in self._apps.values():
            for metadata in versions.values():
                result.update(metadata.passthrough_modules)
        return frozenset(result)

    def unregister(self, name: str, version: str | None = None) -> None:
        """Unregister an App.

        Args:
            name: App name.
            version: Specific version, or None for all versions.
        """
        if name not in self._apps:
            return

        if version is not None:
            self._apps[name].pop(version, None)
            if not self._apps[name]:
                del self._apps[name]
        else:
            del self._apps[name]

    def deprecate(
        self,
        name: str,
        version: str,
        message: str | None = None,
    ) -> None:
        """Mark an App version as deprecated.

        Args:
            name: App name.
            version: Version to deprecate.
            message: Optional deprecation message.
        """
        metadata = self.get(name, version)
        # Create new metadata with deprecated flag
        # (AppMetadata is frozen, so we create a new instance)
        new_metadata = AppMetadata(
            name=metadata.name,
            version=metadata.version,
            app_cls=metadata.app_cls,
            input_type=metadata.input_type,
            output_type=metadata.output_type,
            description=metadata.description,
            tags=metadata.tags,
            entry_points=metadata.entry_points,
            legacy_workflow_types=metadata.legacy_workflow_types,
            deprecated=True,
            deprecation_message=message,
        )
        self._apps[name][version] = new_metadata


@dataclass(kw_only=True)
class TaskNotFoundError(_LegacyErrorCodeMixin, InvalidInputError):
    """Deprecated: use ``application_sdk.app.registry.TaskNotRegisteredError`` — removed in v4.0."""

    code: ClassVar[str] = "INVALID_INPUT_TASK_NOT_FOUND"
    task_name: str | None = None

    def __init__(
        self, app_name: str, task_name: str, *, error_code: ErrorCode | None = None
    ) -> None:
        _deprecation.warn_deprecated(
            "TaskNotFoundError",
            "application_sdk.app.registry.TaskNotRegisteredError",
            "4.0.0",
        )
        InvalidInputError.__init__(
            self, message=f"Task '{task_name}' not found in app '{app_name}'"
        )
        self.app_name = app_name
        self.task_name = task_name
        self._set_legacy_error_code(error_code)


@dataclass(kw_only=True)
class TaskNotRegisteredError(TaskNotFoundError):
    """No task of the requested name is registered for the app.

    ``app_name`` (a base ``AppError`` field) names the app.

    It subclasses the deprecated ``TaskNotFoundError`` only until v4.0, so
    ``except TaskNotFoundError:`` clauses keep matching what the SDK raises;
    constructing it does not warn. v4.0 deletes ``TaskNotFoundError`` and
    re-bases this class onto ``InvalidInputError``.
    """

    code: ClassVar[str] = "INVALID_INPUT_TASK_NOT_FOUND"
    task_name: str | None = None


class TaskRegistry:
    """Registry for Task discovery and registration.

    Tasks are private to their parent App and become Temporal activities.
    This registry tracks all registered tasks for worker setup.
    """

    _instance: "TaskRegistry | None" = None
    _tasks: dict[str, dict[str, "TaskMetadata"]]  # app_name -> task_name -> metadata

    def __new__(cls) -> "TaskRegistry":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._tasks = {}
        return cls._instance

    @classmethod
    def get_instance(cls) -> "TaskRegistry":
        """Get the singleton registry instance."""
        return cls()

    @classmethod
    def reset(cls) -> None:
        """Reset the registry (primarily for testing)."""
        if cls._instance is not None:
            cls._instance._tasks = {}

    def register(
        self,
        app_name: str,
        task_metadata: "TaskMetadata",
    ) -> None:
        """Register a task for an App.

        Args:
            app_name: The parent app name.
            task_metadata: The task metadata.
        """
        if app_name not in self._tasks:
            self._tasks[app_name] = {}

        # Update the app_name on the metadata
        task_metadata.app_name = app_name
        self._tasks[app_name][task_metadata.name] = task_metadata

    def get(self, app_name: str, task_name: str) -> "TaskMetadata":
        """Get a task by app name and task name.

        Args:
            app_name: The parent app name.
            task_name: The task name.

        Returns:
            The TaskMetadata.

        Raises:
            TaskNotRegisteredError: If task not found.
        """
        if app_name not in self._tasks:
            raise TaskNotRegisteredError(
                message=f"Task '{task_name}' not found in app '{app_name}'",
                app_name=app_name,
                task_name=task_name,
            )

        if task_name not in self._tasks[app_name]:
            raise TaskNotRegisteredError(
                message=f"Task '{task_name}' not found in app '{app_name}'",
                app_name=app_name,
                task_name=task_name,
            )

        return self._tasks[app_name][task_name]

    def get_tasks_for_app(self, app_name: str) -> list["TaskMetadata"]:
        """Get all tasks for an App.

        Args:
            app_name: The app name.

        Returns:
            List of TaskMetadata for the app.
        """
        if app_name not in self._tasks:
            return []
        return list(self._tasks[app_name].values())

    def get_all_tasks(self) -> dict[str, list["TaskMetadata"]]:
        """Get all registered tasks grouped by app.

        Returns:
            Dict mapping app_name to list of TaskMetadata.
        """
        return {
            app_name: list(tasks.values()) for app_name, tasks in self._tasks.items()
        }

    def list_apps_with_tasks(self) -> list[str]:
        """List all app names that have registered tasks."""
        return list(self._tasks.keys())

    def get_activity_name(self, app_name: str, task_name: str) -> str:
        """Get the Temporal activity name for a task.

        Args:
            app_name: The parent app name.
            task_name: The task name.

        Returns:
            Activity name in format ``{app_name}:{task_name}``.
        """
        return get_activity_name(app_name, task_name)


def get_activity_name(app_name: str, task_name: str) -> str:
    """Canonical ``{app_name}:{task_name}`` activity-name formatter.

    The single home for the activity-naming rule so app tasks, the injected
    preflight gate, and the worker's collision guard all agree byte-for-byte.
    """
    return f"{app_name}:{task_name}"


def resolve_pool_queue(pool: str) -> str | None:
    """Resolve the Temporal task queue for a named worker pool.

    Resolution order (ADR-0016):

    1. ``ATLAN_POOL_<POOL>_QUEUE`` explicit override — hyphens in the pool
       name are normalised to underscores so ``"cold-tier"`` looks up
       ``ATLAN_POOL_COLD_TIER_QUEUE``.
    2. ``{ATLAN_TASK_QUEUE}-{pool}`` derived from the app's base queue.
    3. ``{atlan-<app>-<deployment>}-{pool}`` derived the same way the worker's
       own base queue is, via :func:`task_queue_from_env`.
    4. ``None`` — nothing in the environment names a queue; the caller must
       handle this.

    Step 3 exists because the ``atlan-app`` chart sets neither env var in steps
    1-2. It sets ``ATLAN_APPLICATION_NAME`` + ``ATLAN_DEPLOYMENT_NAME`` (and, on
    a pool's own pods, ``ATLAN_APP_TASK_QUEUE``), so without it every
    chart-deployed ``@task(pool=...)`` resolved to ``None`` and its activities
    silently ran on the workflow's default queue — the dedicated pool sat idle
    while the main worker absorbed the load it was created to offload. Deriving
    through :func:`task_queue_from_env` reproduces the chart's own
    ``atlan-<app>-<deploymentName>-<pool>`` byte-for-byte, so the routing target
    and the pool worker's poll target agree with no env plumbing.

    Args:
        pool: Validated lowercase kebab-case pool name
            (e.g. ``"heavy"``, ``"cold-tier"``).

    Runs inside the Temporal workflow sandbox: ``_wrap_instance_tasks`` builds a
    wrapper for every task at activation, and the wrapper factory resolves the
    pool. ``os`` must therefore stay imported at module level. This module is a
    sandbox passthrough, but passthrough is applied at import time — a deferred
    ``import os`` inside this function runs while a workflow is executing and
    resolves to the sandbox's restricted proxy, so ``os.environ.get`` raises
    ``RestrictedWorkflowAccessError`` and every app declaring a ``@task(pool=...)``
    fails its first workflow activation, whether or not that task is ever called.

    Returns:
        Resolved task-queue string, or ``None`` if unresolvable.
    """
    env_key = f"ATLAN_POOL_{pool.upper().replace('-', '_')}_QUEUE"
    explicit = os.environ.get(env_key)
    if explicit:
        return explicit
    base_queue = os.environ.get("ATLAN_TASK_QUEUE", "") or (task_queue_from_env() or "")
    return f"{base_queue}-{pool}" if base_queue else None


#: The AAF-* constants this module imported before FND-4299, kept importable
#: from here with a warning until v4.0.0. Literal per entry: the surface gate
#: and gen-deprecations read this table statically.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "APP_ALREADY_REGISTERED": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "APP_NOT_FOUND": (
        "the code ClassVar of a typed application_sdk.errors.AppError subclass",
        "AAF-* codes are a second error vocabulary beside code",
    ),
    "TASK_NOT_FOUND": (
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
