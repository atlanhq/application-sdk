"""The evidence redactor masks every name the SDK calls secret (FND-6164).

The test kit's evidence writer kept its own fragment list, and on a 23-name
probe it disagreed with :func:`~application_sdk.errors.base.is_secret_name` on
10. Six of those were names the SDK masks and the kit shipped whole —
``account_key``, ``accountKey``, ``AZURE_STORAGE_ACCOUNT_KEY``,
``encryption_key``, ``auth_header``, ``sas_key`` — into an evidence bundle that
e2e CI uploads and retains. The kit now takes the union of the SDK rule and its
own broader fragments, so these tests pin both halves: every SDK secret name is
masked, and the kit-only names stay masked.
"""

from __future__ import annotations

import re

import pytest

from application_sdk.errors.base import (
    _SECRET_HEADER_NAMES,
    _SECRET_NAMES_PLURALISABLE,
    is_secret_name,
)
from application_sdk.testing.harness.evidence import (
    PLACEHOLDER,
    EvidenceBundle,
    _is_secret_key,
    redact,
    secrets_from_environment,
)
from tests.unit.errors.test_secret_name_parity import _NAMES as _PARITY_NAMES


def _sdk_listed_names() -> list[str]:
    """Every literal name in the SDK's secret-name lists, read from the lists
    themselves so a name added there is covered here with no edit."""
    names = _SECRET_NAMES_PLURALISABLE.split("|")
    names += re.findall(r"[a-z-]{3,}", _SECRET_HEADER_NAMES)
    return names


#: The probe's names the SDK masks and the kit used to ship whole.
_PROBE_NAMES = [
    "account_key",
    "accountKey",
    "AZURE_STORAGE_ACCOUNT_KEY",
    "encryption_key",
    "auth_header",
    "sas_key",
]

_SDK_SECRET_NAMES = sorted(
    {name for name, secret in _PARITY_NAMES if secret}
    | set(_sdk_listed_names())
    | set(_PROBE_NAMES)
)


@pytest.mark.parametrize("name", _SDK_SECRET_NAMES)
def test_every_sdk_secret_name_is_a_secret_key(name: str) -> None:
    """Every SDK secret name, in its listed, plural, prefixed and upper-case
    forms, is credential-shaped to the evidence redactor."""
    assert is_secret_name(name), f"table drift: SDK no longer calls {name} secret"
    for form in (name, f"{name}s", f"azure_{name}", name.upper()):
        if is_secret_name(form):
            assert _is_secret_key(form), form


@pytest.mark.parametrize(
    "name", ["certificate", "passphrase", "session_id", "token_count", "auth_type"]
)
def test_the_kits_broader_names_stay_its_own(name: str) -> None:
    """The union only adds: names the kit masks beyond the SDK rule keep their
    verdict, and ``auth_type`` stays readable (the module docstring's one
    deliberate omission)."""
    assert _is_secret_key(name) is (name != "auth_type")


def test_a_reading_under_an_account_key_is_masked_whole() -> None:
    """The probe: ``password`` was masked, ``sas_key`` only in its signature,
    and ``account_key`` not at all."""
    bundle = redact(
        EvidenceBundle(
            label="probe",
            readings={
                "account_key": "FAKEACCOUNTKEYVALUE==",
                "sas_key": "sv=2022-11-02&sig=FAKESIG",
                "password": "FAKEPASSWORD",
                "nested": {"encryption_key": "FAKEENCKEY", "count": 3},
            },
        ),
        secrets=(),
    )

    assert bundle.readings == {
        "account_key": PLACEHOLDER,
        "sas_key": PLACEHOLDER,
        "password": PLACEHOLDER,
        "nested": {"encryption_key": PLACEHOLDER, "count": 3},
    }


def test_an_azure_account_key_env_value_is_harvested() -> None:
    """The env path needs no cooperation from the app: a value under an
    account-key name is collected as a literal to scrub everywhere."""
    collected = secrets_from_environment(
        {
            "AZURE_STORAGE_ACCOUNT_KEY": "FAKEAZUREKEY",
            "SDR_SAS_KEY": "FAKESASKEY",
            "HOME": "/root",
        }
    )

    assert set(collected) == {"FAKEAZUREKEY", "FAKESASKEY"}
