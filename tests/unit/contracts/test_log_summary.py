"""``Input._log_summary`` field filtering."""

from __future__ import annotations

import pytest

from application_sdk.contracts.base import Input
from application_sdk.errors.base import is_secret_name

# The substring rule ``_log_summary`` used before FND-5641. The summary must
# never carry a field this rule dropped.
_PRE_FND_5641_SUBSTRINGS = ("credential", "secret", "password", "token", "key", "auth")

# Key-bearing names that ``is_secret_name`` alone lets through (it matches by
# suffix and only on known credential names).
_KEY_BEARING_NAMES = (
    "ssh_key",
    "private_key_passphrase",
    "client_key",
    "tls_key",
    "pem_key",
    "signing_key",
    "hmac_key",
    "master_key",
    "credentials_json",
    "basic_auth",
    "authorization_code",
    "passphrase",
    "key_passphrase",
)

# Names neither rule touches; the summary still shows them.
_PLAIN_NAMES = ("host", "database", "port", "include_filter")


class TestLogSummarySecretNames:
    """``_log_summary`` drops every field the shared name rule
    (``is_secret_name``) drops, and every field the coarser substring rule it
    used before FND-5641 dropped, so it never logs more than either."""

    def test_drops_secret_named_fields_and_key_bearing_lookalikes(self) -> None:
        class ConnInput(Input):
            host: str = "db"
            api_key: str = "FAKE1"
            secret_key: str = "FAKE2"
            account_key: str = "FAKE3"
            passwd: str = "FAKE4"
            credentials: str = "FAKE5"
            client_secret: str = "FAKE6"
            author: str = "a"
            keyspace: str = "ks"
            object_key: str = "k"
            token_count: int = 3
            access_key_id: str = "AKIAFAKEID"
            credential_guid: str = "g1"

        summary = ConnInput()._log_summary()
        declared = set(ConnInput.model_fields) - set(Input.model_fields)
        # FND-6130: the lookalikes the name rule keeps (``author``,
        # ``object_key``, ``access_key_id`` ...) are dropped here too, as they
        # were before FND-5641. The summary is a logging view, so it leans to
        # omission.
        assert {k: v for k, v in summary.items() if k in declared} == {
            "host": "db",
        }

    def test_omits_ssh_key_and_private_key_passphrase(self) -> None:
        class SshInput(Input):
            host: str = "bastion"
            ssh_key: str = "FAKE-SSH-KEY-PLACEHOLDER"
            private_key_passphrase: str = "FAKE-PASSPHRASE-PLACEHOLDER"

        summary = SshInput()._log_summary()

        assert "ssh_key" not in summary
        assert "private_key_passphrase" not in summary
        assert summary["host"] == "bastion"
        assert "FAKE-SSH-KEY-PLACEHOLDER" not in repr(summary)
        assert "FAKE-PASSPHRASE-PLACEHOLDER" not in repr(summary)

    @pytest.mark.parametrize("name", _KEY_BEARING_NAMES)
    def test_omits_key_bearing_names_the_name_rule_keeps(self, name: str) -> None:
        model = type(
            "KeyInput",
            (Input,),
            {"__annotations__": {name: str}, name: "FAKE-VALUE-PLACEHOLDER"},
        )

        summary = model()._log_summary()

        assert name not in summary
        assert "FAKE-VALUE-PLACEHOLDER" not in repr(summary)

    @pytest.mark.parametrize(
        "name",
        [
            *_KEY_BEARING_NAMES,
            "api_key",
            "db_password",
            "client_secret",
            "refresh_token",
            "next_token",
            "access_key_id",
            "author",
            "keyspace",
            *_PLAIN_NAMES,
        ],
    )
    def test_never_keeps_a_name_either_rule_drops(self, name: str) -> None:
        model = type(
            "AnyInput",
            (Input,),
            {"__annotations__": {name: str}, name: "v"},
        )
        dropped_by_either = is_secret_name(name) or any(
            part in name.lower() for part in _PRE_FND_5641_SUBSTRINGS
        )

        kept = name in model()._log_summary()

        if dropped_by_either:
            assert not kept, name
        if name in _PLAIN_NAMES:
            assert kept, name

    def test_nested_input_drops_key_bearing_names(self) -> None:
        class Inner(Input):
            signing_key: str = "FAKE-SIGNING-PLACEHOLDER"
            region: str = "r1"

        class Outer(Input):
            inner: Inner = Inner()

        summary = Outer()._log_summary()

        assert "signing_key" not in summary["inner"]
        assert summary["inner"]["region"] == "r1"
