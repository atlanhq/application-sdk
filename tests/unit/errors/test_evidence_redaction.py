"""Evidence on the wire envelope is redacted where the envelope is built.

``AppError.to_failure_details()`` copies every per-leaf dataclass field into
``evidence``, and string fields such as ``endpoint`` routinely carry a driver
message or a connection string. The envelope reaches Temporal history, the
Automation Engine and logs, so ``FailureDetails`` redacts every evidence value
itself, including pydantic models and dataclasses nested in it (FND-6127).

Every secret below is a synthetic placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass

import pydantic.networks
import pytest
from pydantic import AnyUrl, BaseModel, PostgresDsn, TypeAdapter

from application_sdk.errors.base import redact_wire_value
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import AuthError, SourceUnavailableError
from application_sdk.errors.wire import (
    FailureDetails,
    error_from_failure_details,
)

_PW = "SyntheticPw0001"
_KEY = "SyntheticKey0002"


class _Conn(BaseModel):
    host: str
    password: str


@dataclass
class _Creds:
    api_key: str
    dsn: str


@dataclass(kw_only=True)
class _StructuredEvidenceError(AuthError):
    conn: _Conn | None = None
    creds: _Creds | None = None
    attempts: list[_Conn] | None = None


def test_a_dsn_in_a_string_evidence_field_is_redacted() -> None:
    err = SourceUnavailableError(
        message="cannot reach the source",
        endpoint=f"postgresql://svc:{_PW}@db.example.invalid/x",
    )

    details = err.to_failure_details()

    wire = details.model_dump_json()
    assert _PW not in wire
    assert details.evidence["endpoint"] == "postgresql://***@db.example.invalid/x"


def test_a_nested_pydantic_model_or_dataclass_is_redacted() -> None:
    err = _StructuredEvidenceError(
        message="source rejected the login",
        conn=_Conn(host="db", password=_PW),
        creds=_Creds(api_key=_KEY, dsn=f"UID=sa;PWD={_PW}"),
        attempts=[_Conn(host="replica", password=_PW)],
    )

    wire = err.to_failure_details().model_dump_json()

    assert _PW not in wire
    assert _KEY not in wire
    evidence = err.to_failure_details().evidence
    assert evidence["conn"] == {"host": "db", "password": "***"}
    assert evidence["creds"] == {"api_key": "***", "dsn": "UID=sa;PWD=***"}
    assert evidence["attempts"] == [{"host": "replica", "password": "***"}]


class _UrlConn(BaseModel):
    endpoint: AnyUrl
    dsn: PostgresDsn


@dataclass
class _UrlCreds:
    endpoint: AnyUrl


@dataclass(kw_only=True)
class _UrlEvidenceError(AuthError):
    conn: _UrlConn | None = None
    creds: _UrlCreds | None = None
    endpoint_url: AnyUrl | None = None


def test_credential_bearing_url_objects_are_redacted() -> None:
    # A pydantic URL is not a ``str``, but pydantic serialises it as its full
    # string, userinfo included: inside a model, a dataclass, or bare.
    url = TypeAdapter(AnyUrl).validate_python(f"https://svc:{_PW}@db/x")
    err = _UrlEvidenceError(
        message="cannot reach the source",
        conn=_UrlConn(endpoint=url, dsn=f"postgres://svc:{_PW}@h1,h2/db"),
        creds=_UrlCreds(endpoint=url),
        endpoint_url=url,
    )

    details = err.to_failure_details()

    assert _PW not in details.model_dump_json()
    assert details.evidence["endpoint_url"] == "https://***@db/x"
    assert details.evidence["creds"] == {"endpoint": "https://***@db/x"}
    assert details.evidence["conn"]["endpoint"] == "https://***@db/x"


@pytest.mark.parametrize(
    "url_type",
    [
        getattr(pydantic.networks, name)
        for name in pydantic.networks.__all__
        if name.endswith(("Url", "Dsn"))
    ],
)
def test_every_pydantic_url_type_is_recognised(url_type: type) -> None:
    # Guards the hand-named multi-host DSNs in ``_URL_TYPES`` against a new
    # pydantic URL type that shares neither ``AnyUrl`` nor a named class.
    from application_sdk.errors.base import _URL_TYPES

    assert issubclass(url_type, _URL_TYPES)


def test_a_hand_built_envelope_is_redacted_too() -> None:
    # The reconstruction leaf and any producer that builds the envelope
    # directly go through the same validator.
    details = FailureDetails(
        category=FailureCategory.SOURCE_UNAVAILABLE,
        code="SOURCE_UNAVAILABLE",
        retryable=True,
        message="m",
        evidence={"network_error": f"connect failed: password={_PW}"},
    )

    assert _PW not in details.model_dump_json()


def test_an_envelope_replayed_off_the_wire_is_redacted_and_unchanged() -> None:
    raw = FailureDetails(
        category=FailureCategory.AUTH,
        code="AUTH",
        retryable=False,
        message="m",
        evidence={"endpoint": f"mysql://u:{_PW}@db/x"},
    ).model_dump_json()

    replayed = FailureDetails.model_validate_json(raw)

    assert replayed.model_dump_json() == raw
    assert _PW not in raw


def test_the_reconstruction_leaf_re_serialises_redacted() -> None:
    details = FailureDetails(
        category=FailureCategory.SOURCE_UNAVAILABLE,
        code="UNREGISTERED_CODE_FND_6127",
        retryable=True,
        message="m",
        evidence={"conn": {"host": "db", "token": _KEY}},
    )

    rebuilt = error_from_failure_details(details)

    assert _KEY not in rebuilt.to_failure_details().model_dump_json()


def test_a_secret_named_top_level_key_is_still_rejected() -> None:
    with pytest.raises(ValueError, match="secret-named"):
        FailureDetails(
            category=FailureCategory.AUTH,
            code="AUTH",
            retryable=False,
            message="m",
            evidence={"password": "x"},
        )


class TestRedactWireValueWalksModels:
    def test_a_model_becomes_its_redacted_dump(self) -> None:
        value = _Conn(host=f"https://u:{_PW}@h", password="opaque")

        assert redact_wire_value(value) == {
            "host": "https://***@h",
            "password": "opaque",  # key-name masking is redact_evidence_value's job
        }

    def test_a_dataclass_becomes_its_redacted_fields(self) -> None:
        value = _Creds(api_key="opaque", dsn=f"PWD={_PW}")

        assert redact_wire_value(value) == {"api_key": "opaque", "dsn": "PWD=***"}

    def test_a_dataclass_class_object_is_left_alone(self) -> None:
        assert redact_wire_value(_Creds) is _Creds

    def test_a_self_referential_dataclass_does_not_hang(self) -> None:
        @dataclass
        class _Node:
            label: str
            nxt: object = None

        node = _Node(label=f"PWD={_PW}")
        node.nxt = node

        assert redact_wire_value(node) == {"label": "PWD=***", "nxt": None}

    def test_a_model_whose_dump_raises_is_replaced_not_crashed(self) -> None:
        class _Hostile(BaseModel):
            secret_note: str

            def model_dump(self, *args: object, **kwargs: object) -> dict:  # type: ignore[override]
                raise RuntimeError(f"boom {_PW}")

        out = redact_wire_value(_Hostile(secret_note=_PW))

        assert out == "<unserialisable _Hostile>"
