"""P070 SmallObjectReadWrittenToFile.

A small-object read (``get_bytes`` / ``get_json`` / ``CloudStore.get_bytes``)
written straight into a local file is a file download done through memory. The
negative cases matter as much as the positive ones: parsing the bytes, or
using the value ``get_json`` returns, is what those readers are for.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from conformance.suite.checks._ast_common import _parse_directives
from conformance.suite.checks.prescriptions import check_p070, scan_path


def _check(src: str, filename: str = "app/io.py") -> list:
    return check_p070(ast.parse(src), filename, _parse_directives(src))


def _ids(src: str) -> list[str]:
    return [f.rule_id for f in _check(src) if not f.suppressed]


# ── positive: the write-through-memory forms ────────────────────────────────


@pytest.mark.parametrize(
    "src",
    [
        pytest.param(
            "from pathlib import Path\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    Path(p).write_bytes(await get_bytes(key))\n",
            id="path-write-bytes-inline",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data = await get_bytes(key)\n"
            "    if data is None:\n"
            "        return\n"
            "    p.write_bytes(data)\n",
            id="one-assignment-hop",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data = await get_bytes(key) or b''\n"
            "    p.write_bytes(data)\n",
            id="or-default",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data: bytes | None = await get_bytes(key)\n"
            "    p.write_bytes(data)\n",
            id="annotated-assignment",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    with open(p, 'wb') as f:\n"
            "        f.write(await get_bytes(key))\n",
            id="open-wb-with",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data = await get_bytes(key)\n"
            "    f = open(p, mode='ab')\n"
            "    f.write(data)\n",
            id="open-ab-assigned",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    open(p, 'xb').write(await get_bytes(key))\n",
            id="open-chained",
        ),
        pytest.param(
            "from pathlib import Path\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    with Path(p).open('wb') as f:\n"
            "        f.write(await get_bytes(key))\n",
            id="path-open-wb",
        ),
        pytest.param(
            "import aiofiles\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data = await get_bytes(key)\n"
            "    async with aiofiles.open(p, 'wb') as f:\n"
            "        await f.write(data)\n",
            id="aiofiles",
        ),
        pytest.param(
            "import anyio\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    async with await anyio.open_file(p, 'wb') as f:\n"
            "        await f.write(await get_bytes(key))\n",
            id="anyio-open-file",
        ),
        pytest.param(
            "import anyio\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    await anyio.Path(p).write_bytes(await get_bytes(key))\n",
            id="anyio-path-write-bytes",
        ),
        pytest.param(
            "import json\n"
            "from application_sdk.storage import get_json\n"
            "\n"
            "async def go(key, p):\n"
            "    config = await get_json(key)\n"
            "    with open(p, 'w') as f:\n"
            "        json.dump(config, f)\n",
            id="get-json-json-dump",
        ),
        pytest.param(
            "import json\n"
            "from application_sdk.storage import get_json\n"
            "\n"
            "async def go(key, p):\n"
            "    with open(p, 'a') as f:\n"
            "        json.dump(fp=f, obj=await get_json(key))\n",
            id="get-json-json-dump-fp-keyword",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p, cached):\n"
            "    p.write_bytes(cached or await get_bytes(key))\n",
            id="or-read-in-last-position",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p, ok):\n"
            "    p.write_bytes(ok and await get_bytes(key))\n",
            id="and-read-in-last-position",
        ),
        pytest.param(
            "from application_sdk import storage\n"
            "\n"
            "async def go(store: storage.CloudStore, key, p):\n"
            "    p.write_bytes(await store.get_bytes(key))\n",
            id="cloudstore-attribute-annotation",
        ),
        pytest.param(
            "from application_sdk.storage import CloudStore\n"
            "\n"
            "class Fetcher:\n"
            "    async def go(self, store: CloudStore, key, p):\n"
            "        p.write_bytes(await store.get_bytes(key))\n",
            id="cloudstore-method-annotation",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes as fetch\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await fetch(key))\n",
            id="aliased-import",
        ),
        pytest.param(
            "from application_sdk import storage\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await storage.get_bytes(key))\n",
            id="module-attribute",
        ),
        pytest.param(
            "import application_sdk.storage.ops as ops\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await ops.get_bytes(key))\n",
            id="ops-module-alias",
        ),
        pytest.param(
            "import application_sdk.storage\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await application_sdk.storage.get_bytes(key))\n",
            id="fully-dotted",
        ),
        pytest.param(
            "from application_sdk.storage.ops import _get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await _get_bytes(key))\n",
            id="private-get-bytes",
        ),
        pytest.param(
            "from application_sdk.storage.cloud import CloudStore\n"
            "\n"
            "async def go(creds, key, p):\n"
            "    store = CloudStore.from_credentials(creds)\n"
            "    p.write_bytes(await store.get_bytes(key))\n",
            id="cloudstore-from-credentials",
        ),
        pytest.param(
            "from application_sdk.storage import CloudStore\n"
            "\n"
            "async def go(store: CloudStore, key, p):\n"
            "    data = await store.get_bytes(key=key)\n"
            "    with open(p, 'wb') as f:\n"
            "        f.write(data)\n",
            id="cloudstore-annotated-param",
        ),
        pytest.param(
            "from __future__ import annotations\n"
            "from application_sdk.storage.cloud import CloudStore\n"
            "\n"
            "async def go(store: 'CloudStore | None', key, p):\n"
            "    p.write_bytes(await store.get_bytes(key))\n",
            id="cloudstore-string-optional-annotation",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "class Task:\n"
            "    async def go(self, key, p):\n"
            "        p.write_bytes(await get_bytes(key))\n",
            id="method",
        ),
    ],
)
def test_flags_write_through_memory(src: str) -> None:
    assert _ids(src) == ["P070"]


def test_message_names_download_file() -> None:
    (finding,) = _check(
        "from application_sdk.storage import get_bytes\n"
        "\n"
        "async def go(key, p):\n"
        "    p.write_bytes(await get_bytes(key))\n"
    )
    assert finding.line == 4
    assert "download_file(key, local_path=...)" in finding.message
    assert "download_file_chunked" in finding.message
    assert "get_bytes()" in finding.message


def test_cloudstore_message_names_cloudstore_download() -> None:
    (finding,) = _check(
        "from application_sdk.storage.cloud import CloudStore\n"
        "\n"
        "async def go(creds, key, p):\n"
        "    store = CloudStore.from_credentials(creds)\n"
        "    p.write_bytes(await store.get_bytes(key))\n"
    )
    assert "CloudStore.download(key=..., output_dir=...)" in finding.message


# ── negative: what the small-object readers are for ─────────────────────────


@pytest.mark.parametrize(
    "src",
    [
        pytest.param(
            "from application_sdk.storage import get_json\n"
            "\n"
            "async def go(key):\n"
            "    config = await get_json(key)\n"
            "    return config['threshold']\n",
            id="get-json-dict-use",
        ),
        pytest.param(
            "import json\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key):\n"
            "    return json.loads(await get_bytes(key))\n",
            id="get-bytes-parse",
        ),
        pytest.param(
            "import json\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    marker = json.loads(await get_bytes(key))\n"
            "    p.write_bytes(render(marker))\n",
            id="parse-then-write-is-two-hops",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data = await get_bytes(key)\n"
            "    data = transform(data)\n"
            "    p.write_bytes(data)\n",
            id="rebound-name",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    with open(p, 'rb') as f:\n"
            "        f.write(await get_bytes(key))\n",
            id="read-mode-handle",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p, mode):\n"
            "    with open(p, mode) as f:\n"
            "        f.write(await get_bytes(key))\n",
            id="non-literal-mode",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, sock):\n"
            "    sock.write(await get_bytes(key))\n",
            id="write-to-non-file",
        ),
        pytest.param(
            "import json\n"
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, f):\n"
            "    json.dump(json.loads(await get_bytes(key)), f)\n",
            id="json-dump-of-parsed-bytes",
        ),
        pytest.param(
            "from application_sdk.storage import download_file\n"
            "\n"
            "async def go(key, p):\n"
            "    await download_file(key, local_path=p)\n",
            id="download-file",
        ),
        pytest.param(
            "async def get_bytes(key):\n"
            "    return b''\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await get_bytes(key))\n",
            id="local-function-same-name",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p, get_bytes):\n"
            "    p.write_bytes(await get_bytes(key))\n",
            id="parameter-shadows-import",
        ),
        pytest.param(
            "from other_lib.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await get_bytes(key))\n",
            id="non-sdk-get-bytes",
        ),
        pytest.param(
            "async def go(client, key, p):\n"
            "    p.write_bytes(await client.get_bytes(key))\n",
            id="unknown-receiver-get-bytes",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    data = await get_bytes(key)\n"
            "\n"
            "    def inner(data):\n"
            "        p.write_bytes(data)\n"
            "\n"
            "    inner(b'')\n",
            id="nested-scope-not-followed",
        ),
        pytest.param(
            "from application_sdk.storage import get_bytes\n"
            "\n"
            "async def go(key, p):\n"
            "    p.write_bytes(await get_bytes(key) and b'fixed')\n",
            id="and-discards-the-read",
        ),
        pytest.param(
            "import io\n"
            "import json\n"
            "from application_sdk.storage import get_json\n"
            "\n"
            "async def go(key):\n"
            "    json.dump(await get_json(key), io.StringIO())\n",
            id="json-dump-to-string-buffer",
        ),
        pytest.param(
            "import json\n"
            "from application_sdk.storage import get_json\n"
            "\n"
            "async def go(key, sink):\n"
            "    json.dump(await get_json(key), sink)\n",
            id="json-dump-to-unknown-handle",
        ),
        pytest.param(
            "from application_sdk.storage import CloudStore\n"
            "\n"
            "def outer():\n"
            "    from other_lib import CloudStore\n"
            "\n"
            "    async def helper(store: CloudStore, key, p):\n"
            "        p.write_bytes(await store.get_bytes(key))\n"
            "\n"
            "    return helper\n",
            id="cloudstore-annotation-shadowed-in-enclosing-scope",
        ),
        pytest.param(
            "from application_sdk.storage import CloudStore\n"
            "\n"
            "class CloudStore:\n"
            "    async def get_bytes(self, key):\n"
            "        return b''\n"
            "\n"
            "async def go(store: CloudStore, key, p):\n"
            "    p.write_bytes(await store.get_bytes(key))\n",
            id="cloudstore-name-rebound-at-module",
        ),
    ],
)
def test_does_not_flag(src: str) -> None:
    assert _ids(src) == []


# ── suppression and wiring ──────────────────────────────────────────────────


def test_inline_suppression() -> None:
    findings = _check(
        "from application_sdk.storage import get_bytes\n"
        "\n"
        "async def go(key, p):\n"
        "    # conformance: ignore[P070] 200-byte marker materialised for a CLI\n"
        "    p.write_bytes(await get_bytes(key))\n"
    )
    assert len(findings) == 1
    assert findings[0].suppressed


def test_scan_path_runs_p070(tmp_path: Path) -> None:
    src = tmp_path / "io.py"
    src.write_text(
        "from application_sdk.storage import get_bytes\n"
        "\n"
        "async def go(key, p):\n"
        "    p.write_bytes(await get_bytes(key))\n",
        encoding="utf-8",
    )
    assert "P070" in {f.rule_id for f in scan_path(src, tmp_path)}
