"""FND-6481: identify orjson API uses independently of leftover imports."""

import ast

from conformance.suite.checks._ast_common import (
    _IgnoreDirective,
    collect_import_origins,
    make_finding,
)
from conformance.suite.schema.findings import Finding

from ._stdlib_json import _collect_shadowed_names

_REPLACEMENTS = {
    "loads": "msgspec.json.decode",
    "dumps": "msgspec.json.encode (bytes). Review default= as enc_hook= and native type handling",
    "JSONDecodeError": "msgspec.DecodeError (also catch UnicodeDecodeError for bytes)",
    "JSONEncodeError": "TypeError or msgspec.EncodeError depending on the failure",
    "Fragment": "msgspec.Raw for validated JSON only",
    "OPT_SORT_KEYS": 'order="sorted"',
    "OPT_INDENT_2": "msgspec.json.format(encoded, indent=2)",
    "OPT_APPEND_NEWLINE": r'append b"\n" or use Encoder.encode_lines',
}


def check_orjson(
    tree: ast.Module, file: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    origins = collect_import_origins(tree)
    if not any(origin.split(".")[0] == "orjson" for origin in origins.values()):
        return []
    shadowed = _collect_shadowed_names(tree)
    results = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Import)
            and any(a.name.split(".")[0] == "orjson" for a in node.names)
        ) or (
            isinstance(node, ast.ImportFrom)
            and not node.level
            and (node.module or "").split(".")[0] == "orjson"
        ):
            results.append(
                make_finding(
                    filename=file,
                    rule_id="O008",
                    node=node,
                    message="Remove orjson imports after replacing references with msgspec.json (O007).",
                    directives=directives,
                )
            )
            continue
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            root = node.value.id
            origin = f"{origins.get(root, '')}.{node.attr}"
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            root = node.id
            origin = origins.get(root, "")
        else:
            continue
        if root in shadowed or not origin.startswith("orjson."):
            continue
        replacement = _REPLACEMENTS.get(
            origin.removeprefix("orjson."),
            "review manually and normalize values before msgspec.json.encode",
        )
        results.append(
            make_finding(
                filename=file,
                rule_id="O007",
                node=node,
                message=f"Replace {origin} with {replacement}.",
                directives=directives,
            )
        )
    return results
