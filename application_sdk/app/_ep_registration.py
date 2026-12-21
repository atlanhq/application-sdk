"""Private helpers for App entry-point collection, validation, and registration.

These are extracted from base.py so that ``App.__init_subclass__`` stays a
thin dispatcher. Nothing in this module is part of the public SDK surface.
"""

from __future__ import annotations

import inspect
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, get_type_hints

from temporalio import workflow

from application_sdk.app._artifact_schema_guard import warn_undeclared_artifact_schemas
from application_sdk.app.entrypoint import (
    EntryPointContractError,  # noqa: F401 — deprecated name kept importable from this module (shipped surface); removed with the class in v4.0
    EntryPointDeclarationError,
    EntryPointMetadata,
    UnresolvableEntrypointAnnotationsError,
    get_entrypoint_metadata,
    is_entrypoint,  # noqa: F401 — importable from this module at the last release; the Symbol Removal Check keeps it
)
from application_sdk.app.registry import (
    AppMetadata,
    AppRegistry,
    AppVersionAlreadyRegisteredError,
    TaskRegistry,
)
from application_sdk.app.task import (
    TaskDeclarationError,
    TaskMetadata,
    get_task_metadata,
    is_task,  # noqa: F401 — importable from this module at the last release; the Symbol Removal Check keeps it
)
from application_sdk.common.build_identity import build_identity
from application_sdk.contracts.base import Input, Output
from application_sdk.observability.logger_adaptor import get_logger

if TYPE_CHECKING:
    from application_sdk.app.base import App

_logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Task registration
# ---------------------------------------------------------------------------


def _collect_tasks(cls: type) -> list[TaskMetadata]:
    """Collect the @task methods of an App class, one per task name.

    Tasks dispatch by name, so two distinct functions sharing one would leave
    only one of them registered and route calls to the other one to it.

    Args:
        cls: The App class.

    Returns:
        The task metadata of every @task method, in ``dir(cls)`` order.

    Raises:
        TaskDeclarationError: If two distinct @task functions declare the same
            task name, whether both are on ``cls`` or one is inherited (for
            example ``@task(name="upload")`` on a method that is not
            ``upload`` collides with the framework's own ``upload`` task).
            Overriding an inherited @task under its own attribute name, and
            binding one function to two attributes, stay legal.
    """

    def collision(name: str, first: str, second: str) -> TaskDeclarationError:
        return TaskDeclarationError(
            message=(
                f"{cls.__qualname__}: two methods declare the task name "
                f"'{name}': {first} and {second}. Tasks dispatch "
                f"by name, so only one would be registered and calls to the "
                f"other would run it. Give one of them a different "
                f"@task(name=...)."
            )
        )

    return list(_scan_named(cls, get_task_metadata, collision).values())


class _Named(Protocol):
    """Declaration metadata that dispatches by ``name``."""

    @property
    def name(self) -> str: ...


_MetaT = TypeVar("_MetaT", bound=_Named)


def _scan_named(
    cls: type,
    get_meta: Callable[[object], _MetaT | None],
    collision: Callable[[str, str, str], Exception],
) -> dict[str, _MetaT]:
    """Collect the declarations of ``cls`` that ``get_meta`` finds, one per name.

    The single home of the duplicate-name rule shared by @task and
    @entrypoint: two distinct functions declaring one name is a collision,
    whether both are on ``cls`` or one is inherited. Overriding an inherited
    declaration under its own attribute name (``dir()`` sees one attribute) and
    binding one function to two attributes (the same object twice) stay legal.

    Args:
        cls: The class to scan.
        get_meta: Returns an attribute's declaration metadata, or ``None`` when
            the attribute is not a declaration of this kind.
        collision: Builds the error to raise from the colliding name and the
            two defining qualnames, in sorted attribute-name order.

    Returns:
        The metadata keyed by declared name, in ``dir(cls)`` order.

    Raises:
        Exception: Whatever ``collision`` returns, on the first collision.
    """
    by_name: dict[str, tuple[str, object, _MetaT]] = {}
    for attr_name in dir(cls):
        if attr_name.startswith("_"):
            continue
        attr = getattr(cls, attr_name, None)
        meta = get_meta(attr)
        if meta is None:
            continue
        seen = by_name.get(meta.name)
        if seen is None:
            by_name[meta.name] = (attr_name, attr, meta)
            continue
        seen_attr_name, seen_attr, _ = seen
        if seen_attr is attr:
            continue
        first, second = sorted(
            (
                (seen_attr_name, _defining_qualname(cls, seen_attr_name)),
                (attr_name, _defining_qualname(cls, attr_name)),
            )
        )
        raise collision(meta.name, first[1], second[1])
    return {name: meta for name, (_, _, meta) in by_name.items()}


def _defining_qualname(cls: type, attr_name: str) -> str:
    """Name ``attr_name`` by the class in ``cls``'s MRO that defines it."""
    for klass in cls.__mro__:
        if attr_name in vars(klass):
            return f"{klass.__module__}.{klass.__qualname__}.{attr_name}"
    return f"{cls.__module__}.{cls.__qualname__}.{attr_name}"


def _register_tasks(cls: type, app_name: str) -> None:
    """Register all @task decorated methods for an App class.

    Args:
        cls: The App class.
        app_name: The app's registered name.

    Raises:
        TaskDeclarationError: If two distinct @task methods share a task name
            (see :func:`_collect_tasks`). Nothing is registered then.
    """
    task_registry = TaskRegistry.get_instance()
    for task_meta in _collect_tasks(cls):
        task_registry.register(app_name, replace(task_meta, app_name=app_name))


# ---------------------------------------------------------------------------
# Entry-point collection
# ---------------------------------------------------------------------------


def _resolve_run_hints(cls: type) -> dict[str, Any]:
    """Resolve ``cls.run``'s annotations, failing on names that do not resolve.

    Resolves the same way ``@entrypoint`` and ``@task`` do. Dropping run()
    instead would leave a run()-only app with no workflow, and in a mixed app
    let the alphabetically first ``@entrypoint`` silently become the default.

    Raises:
        UnresolvableEntrypointAnnotationsError: If a string annotation on run()
            cannot be resolved.
    """
    try:
        return get_type_hints(cls.run)
    except NameError:
        raw: dict[str, Any] = getattr(cls.run, "__annotations__", {})
        unresolvable = [k for k, v in raw.items() if isinstance(v, str)]
        if unresolvable:
            raise UnresolvableEntrypointAnnotationsError(
                message=(
                    f"run() on {cls.__name__} has unresolvable annotations for "
                    f"{unresolvable}. Check the names for typos, and import "
                    "Input/Output types at runtime rather than only under "
                    "TYPE_CHECKING. With 'from __future__ import annotations', "
                    "define them at module level."
                ),
            ) from None
        return raw


def _collect_implicit_ep(
    cls: type,
    app_run_stub: object,
) -> EntryPointMetadata | None:
    """Collect the implicit run() entry point from an App class, if present.

    Args:
        cls: The App subclass being registered.
        app_run_stub: The unoverridden ``App.run`` — used to detect whether
            the subclass has a concrete override.

    Returns:
        An ``EntryPointMetadata`` for run(), or ``None`` when run() is absent
        or abstract.

    Raises:
        UnresolvableEntrypointAnnotationsError: If run()'s string annotations
            cannot be resolved (a misspelt name, or a type imported only under
            ``TYPE_CHECKING``).
        EntryPointDeclarationError: If run() annotations are present but invalid.
    """
    if "run" in cls.__dict__:
        run_method: Any = cls.__dict__["run"]
    elif cls.run is not app_run_stub:
        run_method = cls.run
    else:
        run_method = None

    if run_method is None or getattr(run_method, "__isabstractmethod__", False):
        return None

    hints = _resolve_run_hints(cls)

    input_type = hints.get("input")
    output_type = hints.get("return")

    if input_type is None or output_type is None:
        raise EntryPointDeclarationError(
            message=f"run() on {cls.__name__} must have type annotations: "
            f"async def run(self, input: <Input subclass>) -> <Output subclass>"
        )
    if not (isinstance(input_type, type) and issubclass(input_type, Input)):
        raise EntryPointDeclarationError(
            message=f"run() on {cls.__name__}: input type {input_type!r} must be "
            f"a subclass of Input."
        )
    if not (isinstance(output_type, type) and issubclass(output_type, Output)):
        raise EntryPointDeclarationError(
            message=f"run() on {cls.__name__}: output type {output_type!r} must be "
            f"a subclass of Output."
        )
    if input_type is Input:
        raise EntryPointDeclarationError(
            message=f"run() on {cls.__name__}: input type must be a concrete subclass "
            f"of Input, not Input itself. Define a dedicated pydantic model that extends it."
        )
    if output_type is Output:
        raise EntryPointDeclarationError(
            message=f"run() on {cls.__name__}: output type must be a concrete subclass "
            f"of Output, not Output itself. Define a dedicated pydantic model that extends it."
        )

    return EntryPointMetadata(
        name="run",
        input_type=input_type,
        output_type=output_type,
        method_name="run",
        implicit=True,
        default=False,  # adjusted by _build_entry_points when mixed with explicit eps
    )


def _scan_entrypoints(cls: type) -> dict[str, EntryPointMetadata]:
    """Scan a class for @entrypoint-decorated methods.

    Returns a dict keyed by entry-point name, sorted alphabetically by name
    so that auto-default selection is deterministic and matches documentation.

    Entry points dispatch by name (``?entrypoint=<name>``), so two distinct
    functions sharing one would leave only one of them registered and route
    calls meant for the other to it.

    Args:
        cls: The App class to scan.

    Returns:
        Dict mapping entry point name to EntryPointMetadata, sorted by name.

    Raises:
        EntryPointDeclarationError: If two distinct @entrypoint functions
            declare the same entry-point name, whether both are on ``cls`` or
            one is inherited. Overriding an inherited @entrypoint under its own
            attribute name, and binding one function to two attributes, stay
            legal.
    """

    def collision(name: str, first: str, second: str) -> EntryPointDeclarationError:
        return EntryPointDeclarationError(
            message=(
                f"{cls.__qualname__}: two methods declare the entry point name "
                f"'{name}': {first} and {second}. Entry points "
                f"dispatch by name, so only one would be registered and "
                f"?entrypoint={name} would always run it. Give one of "
                f"them a different @entrypoint(name=...)."
            )
        )

    return dict(sorted(_scan_named(cls, get_entrypoint_metadata, collision).items()))


# ---------------------------------------------------------------------------
# Entry-point building and validation
# ---------------------------------------------------------------------------


def _build_entry_points(
    cls: type,
    implicit_ep: EntryPointMetadata | None,
    explicit_eps: dict[str, EntryPointMetadata],
) -> dict[str, EntryPointMetadata]:
    """Build and validate the combined entry-points dict for an App subclass.

    Handles four layout combinations:

    * run()-only — implicit ep, no explicit eps.
    * @entrypoint(s)-only — explicit eps, no implicit ep.
    * Mixed run() + @entrypoint(s) — run() always holds the default.
    * Empty — neither; returns ``{}`` so caller skips registration.

    Args:
        cls: The App subclass (used only for error messages).
        implicit_ep: The run() entry point, or ``None`` if absent.
        explicit_eps: Explicit ``@entrypoint``-decorated methods keyed by ep name.

    Returns:
        Combined ``{name: EntryPointMetadata}`` dict, empty when nothing to register.

    Raises:
        EntryPointDeclarationError: For invalid configurations.
    """
    if not explicit_eps and implicit_ep is None:
        return {}

    entry_points: dict[str, EntryPointMetadata] = {}

    if implicit_ep is not None:
        if explicit_eps:
            # Mixed: run() always has default-precedence. Using
            # @entrypoint(default=True) alongside run() is prohibited.
            explicit_defaults = [ep.name for ep in explicit_eps.values() if ep.default]
            if explicit_defaults:
                raise EntryPointDeclarationError(
                    message=f"{cls.__name__}: cannot use @entrypoint(default=True) when "
                    f"run() is also implemented — run() always has default-precedence "
                    f"in mixed apps. Remove default=True from "
                    f"{sorted(explicit_defaults)} or remove the run() override."
                )
            # run() registers under the name "run", so an explicit
            # @entrypoint(name="run") on another method would replace it below
            # and silently drop one of the two. @entrypoint on run() itself
            # names the same method, so it is not a collision.
            explicit_run = explicit_eps.get("run")
            if explicit_run is not None and explicit_run.method_name != "run":
                raise EntryPointDeclarationError(
                    message=f"{cls.__name__}: @entrypoint method "
                    f"'{explicit_run.method_name}' declares the entry point name "
                    f"'run', which run() already holds. Entry points dispatch by "
                    f"name, so only one would be registered. Give "
                    f"'{explicit_run.method_name}' a different @entrypoint(name=...)."
                )
        # run() is default=True in mixed mode; run()-only apps leave it False
        # and rely on _resolve_default_entrypoint's len==1 path.
        implicit_ep = replace(implicit_ep, default=bool(explicit_eps))
        entry_points["run"] = implicit_ep

    # Validate and add every explicit @entrypoint.
    for ep in explicit_eps.values():
        if not (isinstance(ep.input_type, type) and issubclass(ep.input_type, Input)):
            raise EntryPointDeclarationError(
                message=f"Entry point '{ep.name}' on {cls.__name__}: "
                f"input type {ep.input_type!r} must be a subclass of Input."
            )
        if not (
            isinstance(ep.output_type, type) and issubclass(ep.output_type, Output)
        ):
            raise EntryPointDeclarationError(
                message=f"Entry point '{ep.name}' on {cls.__name__}: "
                f"output type {ep.output_type!r} must be a subclass of Output."
            )
        if implicit_ep is not None and ep.name == "run" and len(explicit_eps) > 1:
            ep = replace(ep, default=True)
        entry_points[ep.name] = ep

    # For @entrypoint-only apps with multiple entry points and no explicit default,
    # auto-mark the alphabetically-first by ep.name so _resolve_default_entrypoint
    # always finds exactly one.
    if implicit_ep is None and len(entry_points) > 1:
        if not any(ep.default for ep in entry_points.values()):
            first_name = min(entry_points)
            entry_points[first_name] = replace(entry_points[first_name], default=True)

    # At most one entry point may be the default.
    defaults = [ep.name for ep in entry_points.values() if ep.default]
    if len(defaults) > 1:
        raise EntryPointDeclarationError(
            message=f"{cls.__name__}: more than one default entry point "
            f"({sorted(defaults)}). At most one entry point may be the default — "
            f"mark one @entrypoint(default=True) or let run() remain the default."
        )

    return entry_points


# ---------------------------------------------------------------------------
# App registration
# ---------------------------------------------------------------------------


def _declaration_line(cls: type) -> int | None:
    """The source line of ``cls``'s class statement, or ``None`` if unknown.

    Python 3.13+ records it as ``__firstlineno__`` in the class namespace.
    Earlier versions get the first line of the functions defined in the class
    body, which is unique to the statement just as well. A class with neither
    (built with ``type()``, or with no methods of its own) has no known line.
    """
    first_line = vars(cls).get("__firstlineno__")
    if isinstance(first_line, int):
        return first_line
    prefix = f"{cls.__qualname__}."
    lines: list[int] = []
    for member in vars(cls).values():
        func = inspect.unwrap(getattr(member, "__func__", member))
        code = getattr(func, "__code__", None)
        qualname = getattr(func, "__qualname__", "")
        if code is not None and qualname.startswith(prefix):
            lines.append(code.co_firstlineno)
    return min(lines) if lines else None


def _same_class_definition(a: type, b: type) -> bool:
    """Whether ``a`` and ``b`` are two executions of one class statement.

    A module re-import or reload, and a script run as ``__main__`` that is
    also imported under its package name, define the class again; that is not
    a second app claiming the name. The same statement means the same
    qualified name, from the same module or the same source file, declared on
    the same line. Two same-named class statements in one module differ in
    line, so the second does not pass as a re-definition of the first.
    """
    if a is b:
        return True
    if a.__qualname__ != b.__qualname__:
        return False
    if a.__module__ != b.__module__:
        try:
            file_a = inspect.getsourcefile(a)
            file_b = inspect.getsourcefile(b)
        except TypeError:
            return False
        if file_a is None or file_b is None:
            return False
        if os.path.realpath(file_a) != os.path.realpath(file_b):
            return False
    line_a, line_b = _declaration_line(a), _declaration_line(b)
    return line_a is None or line_b is None or line_a == line_b


def _class_path(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _refuse_name_claimed_by_another_class(
    registry: AppRegistry,
    cls: type,
    name: str,
    version: str,
    tasks: list[TaskMetadata],
) -> None:
    """Raise when a different class already holds ``name`` at ``version``, or
    holds one of ``cls``'s task names under ``name`` at another version.

    Registration overrides an existing entry only for a re-definition of the
    same class (see :func:`_same_class_definition`). Two distinct classes that
    resolve to one app name would otherwise both import, and whichever was
    imported last would silently replace the other's registry entry and tasks.
    Tasks are keyed by app name alone, not version, so two versions of an app
    defined by different classes collide on every task name they implement
    differently.

    Raises:
        AppVersionAlreadyRegisteredError: A different class holds ``name`` at
            ``version``; names both classes' module paths.
        TaskDeclarationError: A different class holds ``name`` at another
            version and declares a task name ``cls`` also declares, with a
            different function.
    """
    own_funcs = {task_meta.name: task_meta.func for task_meta in tasks}
    for existing in registry.list_all():
        if existing.name != name or _same_class_definition(existing.app_cls, cls):
            continue
        if existing.version == version:
            raise AppVersionAlreadyRegisteredError(
                message=(
                    f"App '{name}' version '{version}' is already registered by "
                    f"{_class_path(existing.app_cls)}; {_class_path(cls)} "
                    f"resolves to the same name and version. Give one of them "
                    f"a different `name` class attribute so neither silently "
                    f"replaces the other."
                ),
                name=name,
                version=version,
            )
        # A task both classes inherit (every framework task) is one function,
        # so replacing it changes nothing; only differing functions collide.
        shared = sorted(
            task_meta.name
            for task_meta in _collect_tasks(existing.app_cls)
            if task_meta.name in own_funcs
            and own_funcs[task_meta.name] is not task_meta.func
        )
        if shared:
            raise TaskDeclarationError(
                message=(
                    f"App '{name}' version '{existing.version}' "
                    f"({_class_path(existing.app_cls)}) and version '{version}' "
                    f"({_class_path(cls)}) both declare the task(s) {shared}. "
                    f"Tasks are registered per app name, not per version, so "
                    f"one version's implementation would replace the other's. "
                    f"Give one of them a different `name` class attribute."
                )
            )


#: Serialises the check-then-register sequence in _apply_app_registration, so
#: two threads defining different classes with one name cannot both pass the
#: duplicate check before either registers. Nothing under it defines a class,
#: so it is never re-entered.
_REGISTRATION_LOCK = threading.Lock()


def _apply_app_registration(
    cls: type[App],
    name: str,
    version: str,
    description: str,
    tags: dict[str, str] | None,
    passthrough_modules: set[str] | None,
    input_type: type[Input],
    output_type: type[Output],
    entry_points: dict[str, EntryPointMetadata] | None = None,
    legacy_workflow_types: Mapping[str, str] | None = None,
) -> None:
    """Register an App class with the AppRegistry.

    Args:
        cls: The App class to register.
        name: App name.
        version: Semantic version string.
        description: Human-readable description.
        tags: Optional tags for categorization.
        passthrough_modules: Modules to pass through sandbox.
        input_type: Input model type.
        output_type: Output model type.
        entry_points: Entry point metadata keyed by entry point name.
        legacy_workflow_types: Inbound-only Temporal type aliases declared on
            the class itself (``{alias: entry-point name}``).
    """
    cls._app_registered = True
    cls._app_name = name
    cls._app_version = version
    # The base-level hook every app inherits with no per-app change (FND-1684).
    # `version` above is the app's own declared semver, which is identical across
    # every build of the same source; this is the identity of the IMAGE, stamped
    # at build time, and it is the only thing a running pod can report that
    # distinguishes the build under test from one shipped months ago. "" when the
    # image carries no stamp — see application_sdk.common.build_identity.
    cls._app_build_id = build_identity()
    cls._input_type = input_type
    cls._output_type = output_type

    if workflow.unsafe.in_sandbox():
        # Temporal's sandbox re-imports the app module for every workflow run,
        # which runs this hook again on a fresh copy of the class. That copy
        # exists only for the run: registering it would overwrite the host's
        # registry entry with a class whose module dies with the sandbox, and
        # would re-register its tasks. Stamp the copy with unregistered
        # metadata so its generated workflow classes can be rebuilt from it
        # (see App.__init_subclass__), and leave the host registries alone.
        cls._app_metadata = AppMetadata(
            name=name,
            version=version,
            app_cls=cls,
            input_type=input_type,
            output_type=output_type,
            module_path=cls.__module__,
            class_name=cls.__name__,
            description=description,
            tags=tags or {},
            passthrough_modules=frozenset(passthrough_modules or set()),
            entry_points=entry_points or {},
            legacy_workflow_types=(
                legacy_workflow_types if legacy_workflow_types is not None else {}
            ),
        )
        return

    # Validate before touching either registry, so a rejected class leaves no
    # half-registered app behind.
    tasks = _collect_tasks(cls)
    registry = AppRegistry.get_instance()
    task_registry = TaskRegistry.get_instance()
    with _REGISTRATION_LOCK:
        _refuse_name_claimed_by_another_class(registry, cls, name, version, tasks)
        metadata = registry.register(
            name=name,
            version=version,
            app_cls=cls,
            input_type=input_type,
            output_type=output_type,
            description=description,
            tags=tags,
            passthrough_modules=passthrough_modules,
            entry_points=entry_points or {},
            # Verbatim on purpose: build_workflow_type_index is the single
            # validation site, and an `or {}` here would silently absorb a
            # falsy bad declaration such as [].
            legacy_workflow_types=legacy_workflow_types,
            # Only a re-definition of the same class gets here with the name
            # and version already taken; _refuse_name_claimed_by_another_class
            # has refused every other claimant.
            allow_override=True,
        )
        for task_meta in tasks:
            task_registry.register(name, replace(task_meta, app_name=name))
    cls._app_metadata = metadata

    # Boundary artifact-schema guard. Runs last so a missing declaration never
    # blocks registration: it is advisory in 3.x and becomes an
    # EntryPointDeclarationError in 4.0 (see _artifact_schema_guard).
    warn_undeclared_artifact_schemas(name, entry_points or {})
