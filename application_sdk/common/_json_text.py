"""Encoding for SDK boundaries whose existing text representation is public."""

import re

import msgspec


def _escape_codepoint(match: re.Match[str]) -> str:
    # JSON uses two UTF-16 surrogate escapes for characters above U+FFFF.
    units = match[0].encode("utf-16-be").hex()
    return "".join("\\u" + units[i : i + 4] for i in range(0, len(units), 4))


def ascii_json_text(value: object) -> str:
    """Keep spaces after separators and ASCII escapes for manifests and credentials."""
    text = msgspec.json.format(msgspec.json.encode(value), indent=0).decode()
    return re.sub(r"[^\x20-\x7e]", _escape_codepoint, text)
