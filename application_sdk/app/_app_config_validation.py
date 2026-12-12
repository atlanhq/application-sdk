"""Class-definition checks for an App's configuration ``ClassVar`` settings.

Every setting below is read long after the class is defined — by the worker at
boot, by an interceptor, or inside a running task — and each reader coerces a
bad value instead of failing: a mistyped posture resolves to soft, a number out
of range is clamped, a bare string becomes a set of letters. That is deliberate
(a typo must never abort a run), but it makes the typo invisible. These checks
move the complaint to import, where the author sees it.

Each problem is a ``DeprecationWarning`` plus a logged WARNING today, and
becomes an :class:`~application_sdk.app.entrypoint.EntryPointDeclarationError`
in :data:`APP_CONFIG_ERROR_VERSION`. The readers' coercion is unchanged.

Only a class's own declarations are checked, so a bad value is reported once,
at the class that wrote it, not again for every subclass that inherits it.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from application_sdk import _deprecation
from application_sdk.handler.contracts import PreflightGateMode
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.preflight.policy import Posture, coerce_gate_mode

if TYPE_CHECKING:
    from application_sdk.app.base import App

logger = get_logger(__name__)

#: The release in which every warning here becomes an
#: ``EntryPointDeclarationError`` at class definition.
APP_CONFIG_ERROR_VERSION = "4.0.0"

#: An explicit ``App.name``: letters, digits, ``.``, ``_`` and ``-``, starting
#: with a letter or digit. It is a segment of the workflow type
#: (``{app}:{entry-point}``), the activity names and the task queue, so a
#: space or a ``:`` breaks routing. Uppercase is allowed: live apps declare
#: PascalCase names.
_APP_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

_POSTURES = frozenset({"hard", "soft"})

#: ``warn_deprecated`` stacklevel that lands on the ``class X(App):`` statement
#: for a direct ``App`` subclass: ``warn_config_problem`` →
#: ``validate_app_config`` → ``App.__init_subclass__`` → ``ABCMeta.__new__`` → the
#: class statement.
#: A template with its own ``__init_subclass__`` adds a frame; the logged line
#: names the class either way.
_STACKLEVEL = 5

#: The same for :func:`resolve_preflight_posture`, which ``App.__init_subclass__``
#: calls directly: ``warn_deprecated`` → ``resolve_preflight_posture`` →
#: ``App.__init_subclass__`` → ``ABCMeta.__new__`` → the class statement.
_POSTURE_STACKLEVEL = 4


def _check_posture(value: object) -> str:
    if isinstance(value, PreflightGateMode):
        return ""
    if isinstance(value, str) and value.strip().lower() in _POSTURES:
        return ""
    return (
        "is not 'hard' or 'soft'; it resolves to soft, so the setting never "
        "blocks — use 'hard' or 'soft'"
    )


def _check_bool(value: object) -> str:
    if isinstance(value, bool):
        return ""
    return "is not a bool; any truthy value (even 'no') turns it on — use True or False"


def _check_str(value: object) -> str:
    return "" if isinstance(value, str) else "is not a str"


def _check_name(value: object) -> str:
    if not isinstance(value, str):
        return "is not a str"
    if value == "" or _APP_NAME_RE.fullmatch(value):
        return ""
    return (
        "is not a valid app name; use letters, digits, '.', '_' and '-' only "
        "(it is part of the workflow type, activity names and task queue)"
    )


def _check_tags(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, Mapping):
        return "is not a dict[str, str]"
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        return "is not a dict[str, str]; every key and value must be a str"
    return ""


def _check_passthrough_modules(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, bytes)):
        return (
            "is a bare string, which is read as a set of its single characters; "
            "wrap it: {'module'}"
        )
    if not isinstance(value, (set, frozenset, list, tuple)):
        return "is not a set of module names"
    if not all(isinstance(m, str) and m for m in value):
        return "is not a set of module names; every element must be a non-empty str"
    return ""


def _int_problem(value: object, clamp: Callable[[object], tuple[int, str]]) -> str:
    # bool is an int subclass; True is a typo for a number here, not 1.
    if isinstance(value, bool) or not isinstance(value, int):
        return "is not an int"
    _, complaint = clamp(value)
    return f"is out of range ({complaint}); the worker clamps it" if complaint else ""


def _check_gate_timeout(value: object) -> str:
    from application_sdk.execution._temporal.preflight_gate import (  # noqa: PLC0415 — only when the setting is declared; keeps App import light
        gate_budget_seconds,
    )

    return _int_problem(value, gate_budget_seconds)


def _check_gate_attempts(value: object) -> str:
    from application_sdk.execution._temporal.preflight_gate import (  # noqa: PLC0415 — only when the setting is declared; keeps App import light
        gate_attempts,
    )

    return _int_problem(value, gate_attempts)


def _check_warmup_ceiling(value: object) -> str:
    from application_sdk.handler._warmup import (  # noqa: PLC0415 — only when the setting is declared
        warmup_ceiling_seconds,
    )

    return _int_problem(value, warmup_ceiling_seconds)


_CHECKS: tuple[tuple[str, Callable[[object], str]], ...] = (
    ("name", _check_name),
    ("version", _check_str),
    ("description", _check_str),
    ("tags", _check_tags),
    ("passthrough_modules", _check_passthrough_modules),
    ("preflight_gate_mode", _check_posture),
    ("artifact_validation_mode", _check_posture),
    ("preflight_gate_timeout_seconds", _check_gate_timeout),
    ("preflight_gate_max_attempts", _check_gate_attempts),
    ("preflight_warmup_ceiling_seconds", _check_warmup_ceiling),
    ("preflight_verify_storage", _check_bool),
)


def _check_warmup_probe_timeout(cls: type[App]) -> str:
    """The probe timeout is bounded by the *effective* ceiling, so it is
    re-checked when either of the two is declared on ``cls``."""
    from application_sdk.handler._warmup import (  # noqa: PLC0415 — only when the setting is declared
        warmup_ceiling_seconds,
        warmup_probe_timeout_seconds,
    )

    ceiling, _ = warmup_ceiling_seconds(cls.preflight_warmup_ceiling_seconds)
    return _int_problem(
        cls.preflight_warmup_probe_timeout_seconds,
        lambda raw: warmup_probe_timeout_seconds(raw, ceiling),
    )


#: The deprecated preflight ClassVars, each with the :class:`Posture` field it
#: became. Kept until v4.0.0; :func:`resolve_preflight_posture` builds the
#: posture from them.
LEGACY_POSTURE_FIELDS: tuple[tuple[str, str], ...] = (
    ("preflight_gate_mode", "gate_mode"),
    ("preflight_warmup_mode", "warmup_mode"),
    ("preflight_gate_timeout_seconds", "gate_timeout_seconds"),
    ("preflight_gate_max_attempts", "gate_max_attempts"),
    ("preflight_warmup_ceiling_seconds", "warmup_ceiling_seconds"),
    ("preflight_warmup_probe_timeout_seconds", "warmup_probe_timeout_seconds"),
    ("preflight_verify_storage", "verify_storage"),
)

_POSTURE_ATTR = "preflight_posture"

#: The checks a declared :class:`Posture`'s fields get: the same as the legacy
#: ClassVar each one replaces. The two modes are typed by ``Posture`` itself.
_POSTURE_FIELD_CHECKS: tuple[tuple[str, Callable[[object], str]], ...] = (
    ("gate_timeout_seconds", _check_gate_timeout),
    ("gate_max_attempts", _check_gate_attempts),
    ("warmup_ceiling_seconds", _check_warmup_ceiling),
    ("verify_storage", _check_bool),
)


def _posture_problems(cls: type[App]) -> list[tuple[str, object, str]]:
    own = cls.__dict__
    if _POSTURE_ATTR not in own:
        return []
    posture = own[_POSTURE_ATTR]
    if not isinstance(posture, Posture):
        return [
            (
                _POSTURE_ATTR,
                posture,
                "is not a Posture (application_sdk.preflight.policy.Posture); "
                "it is ignored and the inherited posture applies",
            )
        ]
    problems = [
        (f"{_POSTURE_ATTR}.{field}", value, problem)
        for field, check in _POSTURE_FIELD_CHECKS
        if (problem := check(value := getattr(posture, field)))
    ]
    from application_sdk.handler._warmup import (  # noqa: PLC0415 — only when the setting is declared
        warmup_ceiling_seconds,
        warmup_probe_timeout_seconds,
    )

    ceiling, _ = warmup_ceiling_seconds(posture.warmup_ceiling_seconds)
    problem = _int_problem(
        posture.warmup_probe_timeout_seconds,
        lambda raw: warmup_probe_timeout_seconds(raw, ceiling),
    )
    if problem:
        problems.append(
            (
                f"{_POSTURE_ATTR}.warmup_probe_timeout_seconds",
                posture.warmup_probe_timeout_seconds,
                problem,
            )
        )
    # Only a value that disagrees: resolve_preflight_posture writes the
    # posture's own values under these names once the class is defined.
    shadowed = [
        attr
        for attr, field in LEGACY_POSTURE_FIELDS
        if attr in own and _legacy_value(attr, own[attr]) != getattr(posture, field)
    ]
    if shadowed:
        problems.append(
            (
                _POSTURE_ATTR,
                posture,
                f"is declared alongside {', '.join(shadowed)}, which "
                f"{'is' if len(shadowed) == 1 else 'are'} ignored; move "
                f"{'it' if len(shadowed) == 1 else 'them'} into the Posture",
            )
        )
    return problems


def config_problems(cls: type[App]) -> list[tuple[str, object, str]]:
    """``(attribute, value, problem)`` for each bad setting ``cls`` declares itself."""
    own = cls.__dict__
    # With a declared Posture the deprecated names are either shadowed (reported
    # by _posture_problems) or, once the class exists, the posture's own values.
    skip = (
        {attr for attr, _ in LEGACY_POSTURE_FIELDS}
        if isinstance(own.get(_POSTURE_ATTR), Posture)
        else set()
    )
    problems = [
        (attr, own[attr], problem)
        for attr, check in _CHECKS
        if attr in own and attr not in skip and (problem := check(own[attr]))
    ]
    problems.extend(_posture_problems(cls))
    probe = "preflight_warmup_probe_timeout_seconds"
    if not skip and (probe in own or "preflight_warmup_ceiling_seconds" in own):
        problem = _check_warmup_probe_timeout(cls)
        if problem:
            problems.append(
                (probe, cls.preflight_warmup_probe_timeout_seconds, problem)
            )
    return problems


def warn_config_problem(cls: type[App], attr: str, value: object, problem: str) -> None:
    """Emit one class-definition complaint as a warning and a log line."""
    # The literals must match APP_CONFIG_ERROR_VERSION: conformance B002/B003
    # read a removal version only from a literal argument.
    message = _deprecation.warn_deprecated(
        "An App configuration ClassVar declared with an invalid value",
        "a valid value",
        "4.0.0",
        note=f"{cls.__module__}.{cls.__qualname__}: {attr} = {value!r} {problem}; "
        "this warning will be an error in v4.0.0 (EntryPointDeclarationError)",
        stacklevel=_STACKLEVEL,
    )
    logger.warning("%s", message)


def validate_app_config(cls: type[App]) -> None:
    """Warn about each configuration ``ClassVar`` ``cls`` declares with a bad value.

    Never raises. The caller skips it inside the workflow sandbox, which
    re-imports app modules on every run (the worker already reported it at
    boot); the check lives there so this module stays free of Temporal.
    """
    for attr, value, problem in config_problems(cls):
        warn_config_problem(cls, attr, value, problem)


def _legacy_value(attr: str, value: object) -> object:
    """A legacy ClassVar's value as its :class:`Posture` field holds it.

    A mode is coerced exactly as the gate always coerced it (a typo is soft).
    A number or flag is kept as declared, out-of-range or mistyped included:
    the worker clamps it at boot, as it always did.
    """
    if attr in ("preflight_gate_mode", "preflight_warmup_mode"):
        return coerce_gate_mode(value)
    return value


def resolve_preflight_posture(cls: type[App], *, warn: bool) -> None:
    """Make ``cls.preflight_posture`` and the deprecated ClassVars agree.

    - ``cls`` declares a :class:`Posture`: it wins, and each deprecated name is
      set from it, so ``cls.preflight_gate_mode`` reads the declared mode.
    - ``cls`` sets any deprecated name: its posture is the inherited one with
      those fields replaced, and a DeprecationWarning names them (when
      ``warn``; the workflow sandbox passes ``False``). The deprecated names
      are left as declared, so ``vars(cls)`` holds only what the author wrote.
    - Neither: everything is inherited.

    Never raises: a declared posture that is not a :class:`Posture` is
    reported by :func:`config_problems` and ignored here.
    """
    own = cls.__dict__
    declared = own.get(_POSTURE_ATTR)
    if isinstance(declared, Posture):
        for attr, field in LEGACY_POSTURE_FIELDS:
            setattr(cls, attr, getattr(declared, field))
        return
    if _POSTURE_ATTR in own:
        # Not a Posture (``None`` included): drop it so readers see the
        # inherited one.
        delattr(cls, _POSTURE_ATTR)
    legacy = [(attr, field) for attr, field in LEGACY_POSTURE_FIELDS if attr in own]
    if not legacy:
        return
    inherited: Posture = cls.preflight_posture
    # A raw number or flag is kept as declared (see _legacy_value); Posture
    # does not check those field types at run time.
    cls.preflight_posture = dataclasses.replace(
        inherited,
        **{field: _legacy_value(attr, own[attr]) for attr, field in legacy},
    )
    if warn:
        names = ", ".join(attr for attr, _ in legacy)
        fields = ", ".join(f"{field}=..." for _, field in legacy)
        # The literals are what conformance B002/B003 read.
        _deprecation.warn_deprecated(
            "Declaring preflight_gate_mode or another App preflight_* ClassVar",
            "preflight_posture = Posture(...) from application_sdk.preflight.policy",
            "4.0.0",
            note=f"{cls.__module__}.{cls.__qualname__} sets {names}; "
            f"declare preflight_posture = Posture({fields}) instead",
            stacklevel=_POSTURE_STACKLEVEL,
        )
