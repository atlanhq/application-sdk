"""``Input._log_summary`` field filtering."""

from __future__ import annotations

from application_sdk.contracts.base import Input


class TestLogSummarySecretNames:
    """``_log_summary`` drops a field by the same name rule the failure envelope
    and ``redact_secrets`` use, not a looser substring match of its own."""

    def test_drops_secret_named_fields_and_keeps_lookalikes(self) -> None:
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
        assert {k: v for k, v in summary.items() if k in declared} == {
            "host": "db",
            "author": "a",
            "keyspace": "ks",
            "object_key": "k",
            "token_count": 3,
            "access_key_id": "AKIAFAKEID",
            "credential_guid": "g1",
        }
