"""The single-model contract check shared by ``@task`` and ``@entrypoint``.

Both decorators require the same shape — exactly one parameter (besides
``self``) extending :class:`~application_sdk.contracts.base.Input`, and a return
type extending :class:`~application_sdk.contracts.base.Output` — and differ only
in the noun in their messages and the error classes they raise. One body here;
each decorator passes its own label and errors.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any, get_type_hints

from application_sdk.contracts.base import Input, Output
from application_sdk.errors.leaves import InvalidInputError

__all__ = ["validate_contract_signature"]


def validate_contract_signature(
    fn: Callable[..., Any],
    *,
    kind: str,
    declaration_error: type[InvalidInputError],
    unresolvable_error: type[InvalidInputError],
) -> tuple[type[Input], type[Output]]:
    """Validate and extract Input/Output types from a decorated method.

    Args:
        fn: The decorated function to validate.
        kind: The noun messages name the method by, e.g. ``"Task"``.
        declaration_error: Raised when the signature breaks the contract.
        unresolvable_error: Raised when string annotations cannot be resolved.

    Returns:
        Tuple of (input_type, output_type).

    Raises:
        InvalidInputError: ``declaration_error`` or ``unresolvable_error``.
    """
    # Callable doesn't guarantee __name__.
    fn_name = getattr(fn, "__name__", repr(fn))
    label = f"{kind} '{fn_name}'"

    params = list(inspect.signature(fn).parameters.values())
    if params and params[0].name == "self":
        params = params[1:]

    if len(params) != 1:
        raise declaration_error(
            message=f"{label} must have exactly one parameter (extending Input), "
            f"got {len(params)} parameters. "
            f"Wrap multiple values in a single Input model."
        )

    # get_type_hints() resolves string annotations (from 'from __future__ import
    # annotations' or explicit string literals) using the function's module globals.
    # Fall back to fn.__annotations__ directly when that resolution fails — this
    # handles the common case where Input/Output types are locally-scoped (e.g. inside
    # a test function) and were never string-ified because 'from __future__' was NOT
    # used; in that case __annotations__ already holds the real type objects.
    # If the annotations are strings that cannot be resolved, raise a clear error.
    try:
        hints = get_type_hints(fn)
    except NameError:
        raw: dict[str, Any] = getattr(fn, "__annotations__", {})
        unresolvable = [k for k, v in raw.items() if isinstance(v, str)]
        if unresolvable:
            raise unresolvable_error(
                message=(
                    f"{label} has unresolvable annotations for {unresolvable}. "
                    "This usually happens when 'from __future__ import annotations' is "
                    "used alongside Input/Output types that are not defined at module "
                    "level. Move the type definitions to module scope (before the App "
                    "class) or remove 'from __future__ import annotations'."
                ),
            ) from None
        hints = raw

    param = params[0]
    input_type = hints.get(param.name)
    if input_type is None:
        raise declaration_error(
            message=f"{label} parameter '{param.name}' must have a type annotation "
            f"extending Input."
        )
    if not (isinstance(input_type, type) and issubclass(input_type, Input)):
        raise declaration_error(
            message=f"{label} parameter '{param.name}' must extend Input base class, "
            f"got {input_type}. Define a pydantic model that extends Input."
        )

    output_type = hints.get("return")
    if output_type is None:
        raise declaration_error(
            message=f"{label} must have a return type annotation extending Output."
        )
    if not (isinstance(output_type, type) and issubclass(output_type, Output)):
        raise declaration_error(
            message=f"{label} return type must extend Output base class, "
            f"got {output_type}. Define a pydantic model that extends Output."
        )

    return input_type, output_type
