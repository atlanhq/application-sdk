"""One secret-name rule, applied the same way by every consumer.

``redact_secrets`` (log lines, envelope free text), the ``FailureDetails``
evidence-key check and ``redact_evidence_value`` (nested evidence values) each
used to keep their own list of secret names, and on a 34-name probe they agreed
on 12: ``secret_key``, ``account_key``, ``apikey`` and ``passwd`` were masked in
a log line but carried readable in the envelope. They now all ask
``is_secret_name``; this table pins that they agree name by name.
"""

from __future__ import annotations

import pytest

from application_sdk.errors.base import is_secret_name, redact_secrets
from application_sdk.errors.wire import (
    redact_evidence_value,
    secret_named_evidence_keys,
)

_OPAQUE = "FAKEOPAQUE1"

#: (name, is it a secret name). Opaque values only: nothing here looks like a
#: credential by content, so only the name can decide.
_NAMES: list[tuple[str, bool]] = [
    # The names the envelope used to let through.
    ("secret_key", True),
    ("account_key", True),
    ("apikey", True),
    ("passwd", True),
    ("pwd", True),
    ("access_key", True),
    ("accountkey", True),
    ("sas_token", True),
    ("session_token", True),
    ("refresh_token", True),
    ("signature", True),
    ("encryption_key", True),
    ("credential", True),
    # The names every list already agreed on.
    ("api_key", True),
    ("password", True),
    ("secret", True),
    ("token", True),
    ("private_key", True),
    ("authorization", True),
    ("cookie", True),
    ("auth_header", True),
    # Prefixed, suffixed, cased and plural forms.
    ("client_secret", True),
    ("db_password", True),
    ("aws_secret_access_key", True),
    ("SecretAccessKey", True),
    ("azure_storage_account_key", True),
    ("oauth_token", True),
    ("github_token", True),
    ("x-api-key", True),
    ("Set-Cookie", True),
    ("credentials", True),
    ("secrets", True),
    ("api_keys", True),
    # Identifiers: they name which key, not the key itself.
    ("access_key_id", False),
    ("aws_access_key_id", False),
    ("private_key_id", False),
    ("credential_guid", False),
    ("sse_kms_key_id", False),
    # Names that only contain a secret word.
    ("author", False),
    ("keyspace", False),
    ("object_key", False),
    ("cache_key", False),
    ("token_count", False),
    ("max_tokens", False),
    ("oauth", False),
    ("auth_type", False),
    ("token_url", False),
    # Pagination cursors.
    ("next_token", False),
    ("page_token", False),
    ("continuation_token", False),
    ("nextToken", False),
    ("nextPageToken", False),
    # Plain fields.
    ("host", False),
    ("username", False),
]


@pytest.mark.parametrize(("name", "secret"), _NAMES, ids=[n for n, _ in _NAMES])
def test_every_consumer_agrees_on_the_name(name: str, secret: bool) -> None:
    assert is_secret_name(name) is secret

    for text in (
        f"{{'{name}': '{_OPAQUE}'}}",
        f"{name}='{_OPAQUE}'",
        f"{name}={_OPAQUE}",
    ):
        assert (_OPAQUE not in redact_secrets(text)) is secret, text

    assert (secret_named_evidence_keys({name: _OPAQUE}) == {name}) is secret

    nested = redact_evidence_value({"conn": {name: _OPAQUE, "host": "db"}})
    assert nested == {"conn": {name: "***" if secret else _OPAQUE, "host": "db"}}
