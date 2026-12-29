"""``OTEL_RESOURCE_ATTRIBUTES`` parsing, held to the OpenTelemetry SDK's reading."""

import pytest
from opentelemetry.sdk.resources import OTELResourceDetector

from application_sdk.observability import utils


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("a=1,b=2", {"a": "1", "b": "2"}),
        (" a = 1 , b = 2 ", {"a": "1", "b": "2"}),
        ("build=YWJj==", {"build": "YWJj=="}),
        ("url=https://x.test/?a=1&b=2", {"url": "https://x.test/?a=1&b=2"}),
        ("team=data%20eng", {"team": "data eng"}),
        ("list=a%2Cb%3Dc", {"list": "a,b=c"}),
        ("empty=", {"empty": ""}),
        ("no_equals,a=1", {"a": "1"}),
        ("", {}),
    ],
)
def test_parse_matches_the_otel_sdk(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: dict[str, str]
) -> None:
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", raw)
    monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)

    assert utils.parse_otel_resource_attributes(raw) == expected
    assert dict(OTELResourceDetector().detect().attributes) == expected


def test_resource_keeps_the_full_value(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "build=YWJj==,service.name=my%20app"
    monkeypatch.setattr(utils, "OTEL_RESOURCE_ATTRIBUTES", raw)

    attributes = utils.build_otel_resource().attributes

    assert attributes["build"] == "YWJj=="
    assert attributes["service.name"] == "my app"
