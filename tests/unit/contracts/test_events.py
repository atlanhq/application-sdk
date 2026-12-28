"""Tests for the lifecycle event data contracts in ``contracts/events.py``."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from application_sdk.contracts.events import WorkerTokenRefreshEventData

_KEM_PUB = (
    "25sYmqc-TLa98RkO4qvLW6JvpgQHaebJyaNXNjc_fAUtFLx4CBcLLhteDFA2bUuoHJKawnUk"
    "fsFMWgwpXdR7Eno13wAUMst6vaGqDUyMUbgY52Ugr6yD1uSlavitAdQ4yasOOcQeJirIF1A3"
    "9NFLNFERX6OL9Wa85KyiEvOg4MrKoCGDqFUaF6RIp4oBTvkqNBGgP1EDBFJvvyjG8HM5I-tH"
    "4Oyoo1uHLgaInNosf0O6x6e6jeZ3mhrPbEOgY2SJW7Cr6kMhkuCPnlWvT_ALAzUIybyoHVU1"
    "lBwU6ax18HsXO8qgEkqH2mkNcLxYUzkHprVs9gTAbnh_zcKPO5a_LkTHjkYNw4wwxQa83rYw"
    "K5i4BXRw4tRQVVOrsUUlFKp_b9y3C1QaGPYm0IoEDosvTpHMZ0EjZYwLE_JAiSqnJKtX2jdd"
    "I_S1dKNFMZvBeaszcUAdLbY9YqA1xOcw_byQFIlBrPVd1bUQw6iiiSdlH6tE-qY7OEWC1uBm"
    "_XoNUNau8RJ_CSh3N2y6EGtpqyJZv9S3sTud9vCERCVZWuXMfbk8fdZdOZNm0Iq82PhZJWdi"
    "frMbI0ozjnLIm0TGuCCg0jc-6yCYgMRQcmkc0ISzhlLAAsvIN-mWEdZSy3w94Fp57NOQbLLA"
    "M4IoRdMM0iOfzvXLKeTD6pcWlRTNo8M2tsQOy1WC22wP3qsj2cBQuCU3klRzFnlxBzdaPmBj"
    "AHs_6kN4J2wP74q3shKqhjvLrNmKMCi-OMRsjat_dpSmiSgPYwC2j1AvZJAf8FmRkPWamYQu"
    "OSdNj4vMpgmfXVMBjroqwwAMhbhDkcBHY1N2OAJPpkUM67FjahA4vgkzgYOeOwUr6uu4q5fP"
    "qqxJJFOa1uluzmrBz2xWzvWwNXBdIkxIhRJTJjKujxVshrfPxpqhLeKugLbNGSMdkmKEyKKi"
    "aBxUYJwk85tzhusv_bJlcSE_Ryy7Pwy4NKAetDo6d0MO4UR9C0UHVMEO-loCNcy9bkuKEmW8"
    "CMcDWfyldnS3Nbd-PtcHZjbPvjxnDQHCf6hYokYT-eyJEhNQiIeTN2kR9Fp6X6YBomCVXeeO"
    "rLkVu5RJy3TGGWe-mRY-GeiE5bKCBkMWdMVGD4dEOOSOrTEWauDO4WszMxFiIWaEiVytiQXI"
    "dpTCgiuEHMHDV_B2LEYn7sdXAgvH4_F5k4Y5eCIV5rmZqZgtmfUHoZwyElGw8hoTuHQHG2vE"
    "PLaD7SVbx9RldFEwWflRJXOi3xqay5lIMIYtm8RvxNKZQrwLwuxme0h6fWJgOnHORkJjw8Cq"
    "oUFNdqQtaFk0TtZ2e9lbZhhn8zjKX4gXfiRAV2COf-uef1OCFoJXwtgUBJtyAviBE7x3slw-"
    "3oyHLdtc_yrA8OnEilpa8sYEWtKqk2JGgnwAJuowAiiJJnQwEvNsWjQ20usjKzWT7xSUZisv"
    "XTEdDYOvAcINQpTC7KnIhUFHCYeXuzalIQmOqFgmQxoBV8HMttCgk9t84-pOR6WVFAEhjwJc"
    "gUVEd5yB7mHOSrc9VGajg7i0xwSJCv3HVo23gz2dL_PUU1XFcQ-25G1sVipUGuHnSkY"
)

_WIRE = {
    "application_name": "example-app",
    "deployment_name": "example-deployment",
    "force_refresh": "true",
    "token_expiry_time": "1781519400.0",
    "time_until_expiry": "90.0",
    "refresh_timestamp": "1781519310.0",
    "app_version": "1.2.3",
    "commit_sha": "abc1234",
    "agent_json_key_alg": "X25519-HKDF-SHA256-A256GCM",
    "agent_json_key_kid": "qBg1ckevJ1MnPs1G",
    "agent_json_key_pub": "kXuPKNutzLP5iWrubeNk4BszRjYYsA5doTxd6wQFt2g",
    # v2-vector-0 in tests/unit/credentials/data/agent_json_envelope_vectors.json
    "agent_json_key_kem_kid": "fRS5_82zGO4fYxrK",
    "agent_json_key_kem_pub": _KEM_PUB,
    "agent_json_key_since": "1781519300",
    "secret_mode": "enterprise",
}


class TestWorkerTokenRefreshEventData:
    def test_wire_payload_round_trips_unchanged(self) -> None:
        """The string-valued token_refresh payload validates and dumps back as-is."""
        assert WorkerTokenRefreshEventData.model_validate(_WIRE).model_dump() == _WIRE

    @pytest.mark.parametrize(
        "field",
        [
            "force_refresh",
            "token_expiry_time",
            "time_until_expiry",
            "refresh_timestamp",
        ],
    )
    def test_flag_and_timing_fields_are_strings(self, field: str) -> None:
        """These four fields are declared ``str``, matching what the wire carries."""
        assert WorkerTokenRefreshEventData.model_fields[field].annotation is str

    def test_rejects_a_typed_bool_flag(self) -> None:
        """A ``bool`` is not silently stringified into the string-typed flag."""
        with pytest.raises(ValidationError):
            WorkerTokenRefreshEventData.model_validate({**_WIRE, "force_refresh": True})

    def test_agent_json_key_fields_are_all_strings(self) -> None:
        """The six agent_json key fields are ``str`` and default to empty."""
        names = [
            n for n in WorkerTokenRefreshEventData.model_fields if "agent_json_key" in n
        ]
        assert names == [
            "agent_json_key_alg",
            "agent_json_key_kid",
            "agent_json_key_pub",
            "agent_json_key_kem_kid",
            "agent_json_key_kem_pub",
            "agent_json_key_since",
        ]
        bare = {k: v for k, v in _WIRE.items() if not k.startswith("agent_json_key")}
        model = WorkerTokenRefreshEventData.model_validate(bare)
        for name in names:
            assert WorkerTokenRefreshEventData.model_fields[name].annotation is str
            assert getattr(model, name) == ""

    def test_image_identity_defaults_to_empty(self) -> None:
        """app_version / commit_sha default to empty on images without build info."""
        data = {
            k: v for k, v in _WIRE.items() if k not in ("app_version", "commit_sha")
        }
        model = WorkerTokenRefreshEventData.model_validate(data)
        assert model.app_version == ""
        assert model.commit_sha == ""


class TestV2EventRegistrationDeprecations:
    """The v2 event-registration models warn; nothing in the SDK reads them."""

    def test_event_filter_warns(self) -> None:
        from application_sdk.contracts.events import EventFilter

        with pytest.warns(DeprecationWarning, match="EventFilterRule"):
            EventFilter(path="event.data.type", operator="==", value="x")

    def test_consumes_warns(self) -> None:
        from application_sdk.contracts.events import Consumes

        with pytest.warns(DeprecationWarning, match="EventTriggerConfig"):
            Consumes(eventId="i", eventType="t", eventName="n", version="1")

    def test_event_registration_warns(self) -> None:
        from application_sdk.contracts.events import EventRegistration

        with pytest.warns(DeprecationWarning, match="removed in v4.0"):
            EventRegistration()
