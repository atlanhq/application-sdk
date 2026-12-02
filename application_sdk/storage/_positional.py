"""Deprecate positional arguments past a storage function's first parameter.

The storage API's rule: a call names one thing positionally, the object it acts
on (a key, a prefix, or the local path ``CloudStore.upload`` reads). Every other
endpoint and the ``store`` are keyword arguments. A payload stays positional
beside its key (``upload_bytes(key, data)``, ``put_json(key, obj)``), because a
``bytes`` or JSON value cannot be mistaken for a key.

The reason is that a key and a local path are both ``str``, and a key also
accepts a ``./local/tmp/...`` path. ``upload_file(local_path, key)`` type-checks
and, when both are real local paths, uploads the wrong file without an error.
Naming the second endpoint makes the swap impossible to write.

The signatures cannot change yet: making a parameter keyword-only breaks every
positional caller, and the Symbol Removal Check blocks it
(``docs/standards/symbols.md``). So :func:`keyword_only_after` keeps the
signature and warns when a caller passes the later parameters positionally.
At the removal version the decorator goes and the parameters become
keyword-only in the signature itself.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Callable
from typing import ParamSpec, TypeVar

from application_sdk import _deprecation

P = ParamSpec("P")
R = TypeVar("R")

#: Attribute a decorated function carries: how many arguments it accepts
#: positionally once the deprecation ends (``self`` included for a method).
POSITIONAL_LIMIT_ATTR = "__storage_positional_limit__"


def _mark_coroutine_function(fn: Callable[..., object]) -> None:
    """Make *fn*, which returns a coroutine, report as a coroutine function.

    ``unittest.mock`` (``autospec``, ``AsyncMock`` detection) and callers that
    branch on ``iscoroutinefunction`` must keep seeing the decorated function
    as async.
    """
    mark = getattr(inspect, "markcoroutinefunction", None)  # Python 3.12+
    if mark is not None:
        mark(fn)
        return
    # Python 3.11: asyncio.iscoroutinefunction, which unittest.mock uses there,
    # honours this marker; inspect.iscoroutinefunction has no marker before 3.12.
    vars(fn)["_is_coroutine"] = vars(asyncio.coroutines)["_is_coroutine"]


def keyword_only_after(
    last_positional: str,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Warn when a caller passes a parameter after *last_positional* positionally.

    Args:
        last_positional: The last parameter that stays positional. Every
            parameter after it becomes keyword-only in v4.0.0.

    Returns:
        A decorator that keeps the function's signature and behaviour and emits
        a ``DeprecationWarning`` that names the parameters passed positionally.
    """

    def decorate(fn: Callable[P, R]) -> Callable[P, R]:
        names = list(inspect.signature(fn).parameters)
        limit = names.index(last_positional) + 1
        later = names[limit:]
        qualname = fn.__qualname__

        def warn(passed: int) -> None:
            moved = ", ".join(later[: passed - limit])
            _deprecation.warn_deprecated(
                f"{qualname}() with {moved} passed positionally",
                "keyword arguments for every parameter after the first",
                "4.0.0",
                note=f"pass {moved} by keyword",
                stacklevel=3,
            )

        # A plain wrapper, also for a coroutine function: it warns when the
        # caller makes the call, so the warning names the caller's line even
        # when the coroutine is awaited later inside a task group.
        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            if len(args) > limit:
                warn(len(args))
            return fn(*args, **kwargs)

        if inspect.iscoroutinefunction(fn):
            _mark_coroutine_function(wrapper)
        setattr(wrapper, POSITIONAL_LIMIT_ATTR, limit)
        return wrapper

    return decorate
