"""Encoding for SDK boundaries whose existing text representation is public."""

import math
import re

import msgspec


def _escape_codepoint(match: re.Match[str]) -> str:
    # JSON uses two UTF-16 surrogate escapes for characters above U+FFFF.
    units = match[0].encode("utf-16-be").hex()
    return "".join("\\u" + units[i : i + 4] for i in range(0, len(units), 4))


def _text_numbers(value: object) -> object:
    """Keep exponent signs and leading zeros in Python's finite float text."""
    if type(value) is float and math.isfinite(value):
        return msgspec.Raw(float.__repr__(value).encode("ascii"))
    if isinstance(value, dict):
        return {k: _text_numbers(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_text_numbers(v) for v in value]
    return value


def ascii_json_text(value: object) -> str:
    """Keep spaces after separators and ASCII escapes for manifests and credentials."""
    text = msgspec.json.format(
        msgspec.json.encode(_text_numbers(value)), indent=0
    ).decode()
    return re.sub(r"[^\x20-\x7e]", _escape_codepoint, text)
