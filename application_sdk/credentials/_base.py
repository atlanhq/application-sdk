"""Shared pydantic base for the built-in typed credentials.

Private: import the concrete types from :mod:`application_sdk.credentials`.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from typing_extensions import deprecated

__all__: list[str] = []


class _TypedCredentialModel(BaseModel, frozen=True):
    """Base of every built-in typed credential.

    ``hide_input_in_errors`` keeps a pydantic ``ValidationError`` from echoing
    the input (the raw secret dict) into its message, which
    :class:`~application_sdk.credentials.errors.CredentialParseError` quotes
    and loggers print.
    """

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    # pydantic's own (deprecated) ``BaseModel.validate`` is a classmethod; this
    # async instance method has to shadow it until v4.0.0 removes the shim.
    # This is the only shadow: every built-in type inherits it.
    @deprecated(
        "Credential.validate() is deprecated and will be removed in v4.0.0. "
        "A typed credential now checks its required fields when it is "
        "constructed or parsed (a missing or empty one raises "
        "CredentialParseError from the resolver), so there is nothing left "
        "for validate() to check. Drop the call."
    )
    async def validate(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        """No-op: required fields are checked at construction.

        .. deprecated:: 3.61
            Required fields are validated when the credential is constructed
            or parsed. Will be removed in v4.0.0.
        """
        return None
