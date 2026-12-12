"""A leaf's category and its retry default agree.

ADR 0013 defines DEPENDENCY_UNAVAILABLE, SOURCE_UNAVAILABLE and TIMEOUT as the
"retrying the same call may succeed" categories, and puts "retry will not help,
state must change" in PRECONDITION or PERMISSION. Category-keyed consumers (the
Automation Engine, SLA dashboards) bucket a DEPENDENCY_UNAVAILABLE failure as an
outage, so a leaf in one of these categories with ``default_retryable=False``
tells those consumers one thing and the retry policy the opposite.

Every leaf in these categories must default to retryable unless it is listed in
:data:`_NON_RETRYABLE_ALLOWED` with the reason the category still fits.
"""

from __future__ import annotations

import pytest

from application_sdk.errors.base import AppError
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.infrastructure.secrets import (
    SdrSecretStoreAccessDeniedError,
    SecretStoreAccessDeniedError,
    SecretStoreError,
)
from application_sdk.storage.errors import (
    ObjectStorePreflightConfigError,
    ObjectStorePreflightError,
    StorageError,
)
from tests.unit.errors.test_identity_classvars import _LEAVES, _qualified

_RETRYABLE_CATEGORIES: frozenset[FailureCategory] = frozenset(
    {
        FailureCategory.DEPENDENCY_UNAVAILABLE,
        FailureCategory.SOURCE_UNAVAILABLE,
        FailureCategory.TIMEOUT,
    }
)

#: Qualified class name -> why a non-retryable default still fits its category.
#: Empty: add an entry only with a reason a reviewer can check.
_NON_RETRYABLE_ALLOWED: dict[str, str] = {}

_IN_SCOPE = [c for c in _LEAVES if c.category in _RETRYABLE_CATEGORIES]


def test_scope_is_not_vacuous() -> None:
    names = {_qualified(c) for c in _IN_SCOPE}
    for anchor in (
        "application_sdk.errors.leaves.DependencyUnavailableError",
        "application_sdk.errors.leaves.SourceUnavailableError",
        "application_sdk.errors.leaves.AppTimeoutError",
        "application_sdk.infrastructure.secrets.SecretStoreError",
    ):
        assert anchor in names, (
            f"discovery missed {anchor}; the guard would pass vacuously"
        )


def test_allowlist_entries_are_live() -> None:
    names = {_qualified(c) for c in _IN_SCOPE}
    stale = sorted(set(_NON_RETRYABLE_ALLOWED) - names)
    assert not stale, f"allowlisted leaves no longer in scope, remove them: {stale}"


@pytest.mark.parametrize("cls", _IN_SCOPE, ids=_qualified)
def test_retryable_category_defaults_to_retryable(cls: type[AppError]) -> None:
    if _qualified(cls) in _NON_RETRYABLE_ALLOWED:
        assert cls.default_retryable is False, (
            f"{_qualified(cls)} is retryable now; drop it from _NON_RETRYABLE_ALLOWED"
        )
        return
    assert cls.default_retryable is True, (
        f"{_qualified(cls)} is {cls.category.name} but default_retryable=False. "
        "ADR 0013 puts 'retry will not help, state must change' in PRECONDITION "
        "or PERMISSION; re-parent the class under that categorical leaf (keep the "
        "domain base in the MRO for except-compatibility), or list it in "
        "_NON_RETRYABLE_ALLOWED with the reason the category still fits."
    )


class TestSecretStoreAccessDenied:
    """A hosted-mode IAM or KMS denial is PERMISSION, not a dependency outage."""

    def test_identity(self) -> None:
        assert SecretStoreAccessDeniedError.category is FailureCategory.PERMISSION
        assert (
            SecretStoreAccessDeniedError.code == "PERMISSION_SECRET_STORE_ACCESS_DENIED"
        )
        assert SecretStoreAccessDeniedError.audience is Audience.PLATFORM
        assert SecretStoreAccessDeniedError.default_retryable is False

    def test_still_caught_as_secret_store_error(self) -> None:
        err = SecretStoreAccessDeniedError(
            "denied", secret_name="example-secret", retryable=False
        )
        assert isinstance(err, SecretStoreError)
        assert err.secret_name == "example-secret"
        assert err.message == "denied"
        assert err.effective_retryable is False

    def test_positional_message_keeps_working(self) -> None:
        err = SecretStoreAccessDeniedError("denied")
        assert err.message == "denied"
        assert err.effective_retryable is False

    def test_sdr_twin_is_unchanged(self) -> None:
        assert issubclass(SdrSecretStoreAccessDeniedError, SecretStoreAccessDeniedError)
        assert SdrSecretStoreAccessDeniedError.category is FailureCategory.PRECONDITION
        assert SdrSecretStoreAccessDeniedError.audience is Audience.USER
        assert (
            SdrSecretStoreAccessDeniedError.code
            == "PRECONDITION_SECRET_STORE_ACCESS_DENIED"
        )
        err = SdrSecretStoreAccessDeniedError("denied", secret_name="example-secret")
        assert err.secret_name == "example-secret"
        assert err.suggested_action


class TestObjectStorePreflight:
    """The boot probe splits: transient failures stay a retryable outage, and a
    failure only a config change clears is PRECONDITION."""

    def test_transient_identity(self) -> None:
        assert (
            ObjectStorePreflightError.category is FailureCategory.DEPENDENCY_UNAVAILABLE
        )
        assert (
            ObjectStorePreflightError.code == "DEPENDENCY_UNAVAILABLE_STORAGE_PREFLIGHT"
        )
        assert ObjectStorePreflightError.audience is Audience.APP_OWNER
        assert ObjectStorePreflightError.default_retryable is True

    def test_config_identity(self) -> None:
        assert ObjectStorePreflightConfigError.category is FailureCategory.PRECONDITION
        assert ObjectStorePreflightConfigError.code == "PRECONDITION_STORAGE_PREFLIGHT"
        assert ObjectStorePreflightConfigError.audience is Audience.APP_OWNER
        assert ObjectStorePreflightConfigError.default_retryable is False

    def test_config_error_still_caught_as_preflight_and_storage_error(self) -> None:
        err = ObjectStorePreflightConfigError("store a: denied", failure_count=1)
        assert isinstance(err, ObjectStorePreflightError)
        assert isinstance(err, StorageError)
        assert err.message == "store a: denied"
        assert err.failure_count == 1
        assert err.effective_retryable is False
