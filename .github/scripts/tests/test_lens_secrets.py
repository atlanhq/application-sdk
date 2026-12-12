"""lens: secrets kept out of prompts, and the checks ported from connector-reviewer (FND-5323)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    COMMENT,
    DIFF,
    OPAQUE_KEY,
    PRICE,
    SRC_V1,
    SRC_V2,
    SRC_V2_NEXT,
    Script,
    _factory,
    _is_approach,
    _ws,
    cfg_for,
    decode_state,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import __main__ as cli
from lens import agent as agent_mod
from lens import findings as findings_mod
from lens import report as report_mod
from lens import review as review_mod
from lens.agent import BundleResult
from lens.config import Config, validate
from lens.findings import Finding, PRState
from lens.identity import IDENTITY
from lens.review import (
    SUMMARY_MARKER,
    RunResult,
    render_summary,
    run,
)
from lens.rules import load_rules
from lens.tools import (
    Workspace,
    read_diff,
)
from reviewer_core import bundle as bundle_mod
from reviewer_core import holistic
from reviewer_core import llm as llm_mod
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.index import build_index
from reviewer_core.llm import (
    Client,
    Ledger,
    Price,
)
from reviewer_core.select import select_files

# ---- no secret reaches any prompt (FND-5327) -----------------------------------------
#
# Selection and `read_diff` refused a file that may hold secrets, but the approach
# check (a later round hands it the whole PR's diff), verify's round diff, the
# base-branch check of a new finding and `/lens recheck` did not. Reproduced
# live: round 1 a PR of only `.env` (no model call), round 2 a one-line code
# change, and the approach check's first prompt held the `.env` diff.

# Fake values: what must never be in a request body.
BASE_TOKEN = "tok-base-0c41-not-real"
BASE_PASSWORD = "pw-base-9d2e-not-real"
R1_TOKEN = "tok-r1-5e1f-not-real"
R1_PASSWORD = "pw-r1-77aa-not-real"
R3_TOKEN = "tok-r3-a3b9-not-real"
SECRET_VALUES = (BASE_TOKEN, BASE_PASSWORD, R1_TOKEN, R1_PASSWORD, R3_TOKEN)
SETTINGS = "app/settings.cfg"  # where the rename scenario moves `.env` to


def _env(token: str, password: str) -> str:
    # Quoted, so the file even parses as Python: a base copy that parses is
    # shown. The comment is a line a finding can quote without quoting a value.
    return (
        f'# example settings\nEXAMPLE_TOKEN="{token}"\n'
        f'EXAMPLE_DB_PASSWORD="{password}"\n'
    )


def _diff_of(path: str, old: str | None, new: str, old_path: str | None = None) -> str:
    """A unified diff of one whole file: added (`old` None), modified, or renamed
    from `old_path` with changes."""
    a = old_path or path
    head = [f"diff --git a/{a} b/{path}"]
    if old is None:
        head += ["new file mode 100644", "--- /dev/null"]
    elif old_path:
        head += ["similarity index 50%", f"rename from {a}", f"rename to {path}"]
        head += [f"--- a/{a}"]
    else:
        head += [f"--- a/{a}"]
    head += [f"+++ b/{path}"]
    olds = (old or "").splitlines()
    news = new.splitlines()
    body = [f"@@ -{1 if olds else 0},{len(olds)} +1,{len(news)} @@"]
    body += [f"-{x}" for x in olds] + [f"+{x}" for x in news]
    return "\n".join(head + body) + "\n"


SRC_V2_DIFF = _diff_of("application_sdk/storage/fetch.py", SRC_V1, SRC_V2)
SRC_NEXT_RANGE = _diff_of("application_sdk/storage/fetch.py", SRC_V2, SRC_V2_NEXT)
SRC_NEXT_DIFF = _diff_of("application_sdk/storage/fetch.py", SRC_V1, SRC_V2_NEXT)

COMMENT_NEXT = {
    "path": "application_sdk/storage/fetch.py",
    "existing_code": "    return {k: fetch(client, k) for k in keys}",
    "severity": "high",
    "category": "bug",
    "title": "fetch_many raises on the first missing key",
    "content": "fetch decodes None for a missing key, so one missing key fails the batch.",
}


class SecretRecorder:
    """A transport that keeps every request body as sent, from every client the
    run creates (the approach check runs on a client of its own), and replays
    the approach check's replies and the rest from separate queues."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.approach: list[Any] = []
        self.rest: list[Any] = []

    def __call__(self, body: dict[str, Any]) -> Any:
        self.sent.append(json.dumps(body))
        queue = self.approach if _is_approach(body) else self.rest
        if queue:
            return queue.pop(0)
        if _is_approach(body):
            return response(
                [tool_call("approach_verdict", {"verdict": "sound", "problem": "p"})]
            )
        return response([tool_call("task_done", {"state": "DONE"})])

    def leaked(self) -> list[str]:
        return [v for v in SECRET_VALUES if any(v in s for s in self.sent)]

    def look_for_the_secret(self) -> None:
        """The approach check searches for the variable and reads both paths,
        as the live run did: a lookup reply must not carry the value either."""
        self.approach += [
            response(
                [
                    tool_call("search_code", {"search_text": "EXAMPLE_TOKEN"}, 0),
                    tool_call("read_file", {"file_path": ".env"}, 1),
                    tool_call("read_file", {"file_path": SETTINGS}, 2),
                ]
            ),
            response(
                [tool_call("approach_verdict", {"verdict": "sound", "problem": "p"})]
            ),
        ]


def _secret_scenario(repo: Path, kind: str) -> tuple[Any, dict[int, tuple[str, str]]]:
    """The fake GitHub and, per round, (range diff, whole-PR diff).

    `change`: round 1 adds `.env`, round 3 changes it again. `rename`: the base
    branch has `.env`, round 1 renames it to SETTINGS with a change, round 3
    changes SETTINGS (in that round's range, an ordinary change). Round 2 is a
    code change, round 3 one more."""
    base_env = _env(BASE_TOKEN, BASE_PASSWORD)
    r1_env = _env(R1_TOKEN, R1_PASSWORD)
    r3_env = _env(R3_TOKEN, R1_PASSWORD)
    gh = fake_github()
    files: dict[tuple[str, str], str] = {}
    gh.files = files
    if kind == "change":
        path = ".env"
        r1 = _diff_of(path, None, r1_env)
        r3_range = _diff_of(path, r1_env, r3_env)
        r3_pr = _diff_of(path, None, r3_env)
    else:
        (repo / ".env").write_text(base_env)  # the base checkout
        files[(".env", "b0")] = base_env  # the merge base, read by recheck
        path = SETTINGS
        r1 = _diff_of(path, base_env, r1_env, old_path=".env")
        r3_range = _diff_of(path, r1_env, r3_env)
        r3_pr = _diff_of(path, base_env, r3_env, old_path=".env")
    for head, env in (("h1", r1_env), ("h2", r1_env), ("h3", r3_env)):
        files[(path, head)] = env
    for head, src in (("b0", SRC_V1), ("h1", SRC_V1), ("h2", SRC_V2)):
        files[("application_sdk/storage/fetch.py", head)] = src
    files[("application_sdk/storage/fetch.py", "h3")] = SRC_V2_NEXT
    rounds = {
        1: (r1, r1),
        2: (SRC_V2_DIFF, r1 + SRC_V2_DIFF),
        3: (r3_range + SRC_NEXT_RANGE, r3_pr + SRC_NEXT_DIFF),
    }
    gh.diffs = {("b0", "h1"): r1}
    return gh, rounds


def _review_reply(comment: dict[str, Any]) -> list[Any]:
    """A line review that raises `comment`, then the fact-check that keeps it."""
    return [
        response(
            [
                tool_call("code_comment", {"comments": [comment]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    ]


@pytest.mark.parametrize("kind", ["change", "rename"])
def test_a_secret_file_reaches_no_prompt_in_any_round(repo: Path, kind: str):
    """Round 1 is the secret file alone: no model call. Round 2 is a code change,
    so the approach check runs for the first time, on the whole PR's diff.
    Round 3 changes the secret file again (`/lens force`, so the approach check
    runs again) and raises a new blocking finding: verify, the base-branch check
    and the line review all see that round's range. Then `/lens recheck`. Not
    one request body carries a secret value."""
    gh, rounds = _secret_scenario(repo, kind)
    rec = SecretRecorder()
    rules = load_rules(repo / ".github" / "lens")

    def review(head: str, prev: str, n: int, *, force: bool = False) -> RunResult:
        gh.head = head
        gh.diffs[(prev, head)] = rounds[n][0]
        gh.diffs[("b0", head)] = rounds[n][1]
        return run(
            gh=gh,
            number=1,
            root=repo,
            cfg=cfg_for(repo),
            rules=rules,
            client_factory=_factory(rec),
            force=force,
        )

    first = review("h1", "b0", 1)
    assert rec.sent == []  # nothing else in the PR: no model call
    assert any("may hold secrets" in why for _, why in first.skipped_files)

    rec.look_for_the_secret()
    rec.rest += _review_reply(COMMENT)
    second = review("h2", "h1", 2)
    assert second.mode == "incremental"
    assert second.state is not None
    assert (state_of(second).approach or {}).get("problem") == "p"  # the check ran

    rec.look_for_the_secret()
    rec.rest += [response([tool_call("task_done", {"state": "DONE"})])]  # verify
    rec.rest += _review_reply(COMMENT_NEXT)
    third = review("h3", "h2", 3, force=True)
    assert third.mode == "incremental"
    assert any("may hold secrets" in why for _, why in third.skipped_files)

    review_mod.recheck(
        gh=gh,
        number=1,
        ids=[state_of(second).findings[0].id],
        reason="",
        root=repo,
        cfg=cfg_for(repo),
        client_factory=_factory(rec),
        actor="author",
    )

    # Every path that builds a prompt ran: the approach check twice, verify,
    # the base-branch check of a new finding, and the recheck.
    assert sum("approach_verdict" in s for s in rec.sent) >= 4
    assert sum("<changes_this_round>" in s for s in rec.sent) >= 2
    assert any("<at_merge_base>" in s for s in rec.sent)
    assert rec.leaked() == []


def test_a_finding_on_a_file_renamed_from_env_shows_no_base_copy(repo: Path):
    """Verify's <at_base_branch> reads the base checkout at a renamed file's old
    path, and `/lens recheck` reads the merge base there: for a file renamed
    from `.env`, that is the secret file itself. Nor is its PR-head text read:
    it is the `.env` content under an ordinary name."""
    gh, rounds = _secret_scenario(repo, "rename")
    f = Finding(SETTINGS, 1, "medium", "bug", "t", "b", "# example settings")
    f.id = "F-5ec0de"
    st = PRState(round=1, reviewed_head="h1", model=cfg_for(repo).model, findings=[f])
    gh.comments.append(
        {
            "id": 1,
            "body": SUMMARY_MARKER + st.encode(),
            "user": {"login": "atlan-app-fleet[bot]"},
        }
    )
    gh.head = "h2"
    gh.diffs[("h1", "h2")], gh.diffs[("b0", "h2")] = rounds[2]
    rec = SecretRecorder()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(rec),
    )
    assert res.mode == "incremental"
    verify = [s for s in rec.sent if "<at_base_branch>" in s]
    assert verify and "may hold secrets" in verify[0]
    review_mod.recheck(
        gh=gh,
        number=1,
        ids=[f.id],
        reason="",
        root=repo,
        cfg=cfg_for(repo),
        client_factory=_factory(rec),
        actor="author",
    )
    assert any("<at_merge_base>" in s for s in rec.sent)
    assert rec.leaked() == []


def test_model_visible_drops_secrets_and_excluded_files():
    from reviewer_core.select import DEFAULT_EXCLUDE, model_visible  # noqa: PLC0415

    files = parse_unified_diff(
        _diff_of(".env", None, _env(R1_TOKEN, R1_PASSWORD))
        + _diff_of(SETTINGS, "A=1\n", "A=2\n", old_path="config/.env.prod")
        + _diff_of(".env.example", None, "EXAMPLE_TOKEN=\n")
        + _diff_of("uv.lock", "a\n", "b\n")
        + _diff_of("fixtures/big.json", "{}\n", "[]\n")
        + SRC_V2_DIFF
    )
    exclude = (*DEFAULT_EXCLUDE, "fixtures/**")
    kept = [fd.path for fd in model_visible(files, exclude)]
    assert kept == [".env.example", "application_sdk/storage/fetch.py"]
    # No exclude list lets a secret through, an empty one included.
    assert [fd.path for fd in model_visible(files, ())] == [
        ".env.example",
        "uv.lock",
        "fixtures/big.json",
        "application_sdk/storage/fetch.py",
    ]


def test_lens_excludes_its_capability_manifest_and_binary_images():
    """lens's exclude list is the shared one plus its own generated manifest
    (FND-5640): neither the manifest nor an image reaches the model, from the
    line review's selection or the approach check's `model_visible`."""
    from lens.config import DEFAULT_EXCLUDE  # noqa: PLC0415
    from reviewer_core.select import model_visible  # noqa: PLC0415

    generated = [
        "docs/agents/sdk-capabilities.md",
        "docs/img/a.png",
        "docs/img/b.jpeg",
        "docs/img/c.gif",
        "docs/img/d.ico",
        "docs/img/e.webp",
        "docs/img/f.svg",
    ]
    files = parse_unified_diff(
        "".join(_diff_of(p, "a\n", "b\n") for p in generated) + SRC_V2_DIFF
    )
    kept = ["application_sdk/storage/fetch.py"]
    assert [fd.path for fd in model_visible(files, DEFAULT_EXCLUDE)] == kept
    sel = review_mod.select_files(files, exclude=DEFAULT_EXCLUDE)
    assert [fd.path for fd in sel.reviewed] == kept
    assert sorted(p for p, _ in sel.skipped) == sorted(generated)


def test_a_later_rounds_change_to_a_file_renamed_from_env_is_still_a_secret():
    """The round's range shows the renamed file as an ordinary change."""
    pr = parse_unified_diff(_diff_of(SETTINGS, "A=1\n", "A=2\n", old_path=".env"))
    [later] = parse_unified_diff(_diff_of(SETTINGS, "A=2\n", "A=3\n"))
    [kept] = review_mod.secret_origin([later], pr)
    assert kept.old_path == ".env" and kept.hunks == later.hunks
    assert review_mod.select_files([kept]).reviewed == []


def test_the_round_diff_and_the_approach_input_never_render_a_secret(repo: Path):
    files = parse_unified_diff(
        _diff_of(".env", None, _env(R1_TOKEN, R1_PASSWORD)) + SRC_V2_DIFF
    )
    text = review_mod.round_diff(files, [])
    assert "application_sdk/storage/fetch.py" in text and R1_TOKEN not in text
    rec = SecretRecorder()
    client = _factory(rec)(Ledger(1.0))
    ws, _ = _ws(repo)
    ac = holistic.check(
        client, ws, files, {"title": "t", "body": ""}, review_mod.APPROACH
    )
    assert ac.ran and rec.sent and rec.leaked() == []
    # A PR of nothing but the secret file has no approach check to run.
    rec.sent.clear()
    holistic.check(
        client, ws, files[:1], {"title": "t", "body": ""}, review_mod.APPROACH
    )
    assert rec.sent == []


# Every function that renders a diff into text. A prompt built from a diff must
# take its files through `select.model_visible` (or, for the line review,
# `select_files`); a new one fails here until it is checked and listed.
_DIFF_RENDERERS = {
    "agent.py": {"build_context", "_reflect"},
    "manifest.py": {"initial_sources"},
    "bundle.py": {
        "diff_tokens",
        "group",
        "_split",
        "_parts",
    },  # token estimates, no prompt
    "holistic.py": {"build_input"},
    "review.py": {"round_diff"},
    "tooling.py": {"read_diff"},
}


def test_every_diff_rendered_into_a_prompt_is_a_known_path():
    import ast  # noqa: PLC0415

    # The reviewer's own modules, and the engine it shares (`reviewer_core`).
    scripts = Path(__file__).resolve().parents[1]
    found: dict[str, set[str]] = {}
    for src in sorted(
        [*(scripts / "lens").glob("*.py"), *(scripts / "reviewer_core").glob("*.py")]
    ):
        tree = ast.parse(src.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "render"
                    and fn.name != "render"
                ):
                    found.setdefault(src.name, set()).add(fn.name)
    assert found == _DIFF_RENDERERS


# ---- ported from connector-reviewer (FND-5323): secrets, state block, prices, placement -------


def _changed(path: str, n: int = 1) -> str:
    body = "".join(f"+line{i}\n" for i in range(n))
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{n} @@\n{body}"


def test_redact_masks_the_configured_key_whatever_its_shape():
    assert OPAQUE_KEY in llm_mod.redact(f"bad key {OPAQUE_KEY}")
    Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=Script(),
        api_key=OPAQUE_KEY,
    )
    assert llm_mod.redact(f"bad key {OPAQUE_KEY}") == "bad key [key]"
    # A short key is still a key.
    llm_mod.register_secret("k7Q")
    assert llm_mod.redact("echoed k7Q back") == "echoed [key] back"
    # An empty value registers nothing.
    llm_mod.register_secret("")
    assert llm_mod.redact("text") == "text"


def test_the_cli_registers_the_gateway_key_before_anything_else(
    monkeypatch: pytest.MonkeyPatch,
):
    """An error raised before a client exists (a bad config, a GitHub failure)
    is masked too: the key is registered as soon as the arguments are read."""
    monkeypatch.setenv("LENS_GATEWAY_KEY", OPAQUE_KEY)
    monkeypatch.setattr(cli.approve, "run_step", lambda repo, decision: 0)
    assert cli.main(["approve", "--repo", "o/r", "--decision", "d.json"]) == 0
    assert llm_mod.redact(f"echo {OPAQUE_KEY}") == "echo [key]"


def test_a_rejected_key_echoed_by_the_gateway_is_not_published():
    def meta(path):
        return 401, json.dumps({"error": f"invalid key {OPAQUE_KEY} / sk-abc123XYZ"})

    c = Client(
        identity=IDENTITY,
        model="gpt-6-luna",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=Script(),
        meta_transport=meta,
        api_key=OPAQUE_KEY,
    )
    reason = c.preflight(min_budget_usd=0.05)
    assert reason is not None and "rejected" in reason
    assert OPAQUE_KEY not in reason and "sk-abc123XYZ" not in reason


def test_an_unreachable_gateway_error_is_redacted():
    def meta(path):
        raise OSError(f"proxy refused Bearer {OPAQUE_KEY}")

    c = Client(
        identity=IDENTITY,
        model="gpt-6-luna",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=Script(),
        meta_transport=meta,
        api_key=OPAQUE_KEY,
    )
    reason = c.preflight(min_budget_usd=0.05)
    assert reason is not None and reason.startswith("gateway unreachable")
    assert OPAQUE_KEY not in reason


def test_the_run_report_redacts_errors_whatever_recorded_them():
    """The report is the boundary to the Actions log and the uploaded artifact:
    an error recorded upstream without redaction is still masked there."""
    llm_mod.register_secret(OPAQUE_KEY)
    leak = f"gateway said: invalid key {OPAQUE_KEY}"
    event = {
        "n": 1,
        "stage": "review:storage",
        "status": 401,
        "latency_ms": 12,
        "attempt": 0,
        "error": leak,
    }
    assert OPAQUE_KEY not in report_mod.call_line(event)
    res = RunResult(
        "reviewed",
        mode="full",
        state=PRState(),
        calls=[event],
        bundles=[
            BundleResult(
                label="storage",
                error=leak,
                refusal={"stage": "review:storage", "error": leak},
            )
        ],
    )
    built = report_mod.build(res)
    assert OPAQUE_KEY not in json.dumps(built)
    assert event["error"] == leak, "the run's own record is not rewritten"


@pytest.mark.parametrize(
    "path",
    [".env", "deploy/.env.production", "certs/server.pem", "id_rsa", ".netrc"],
)
def test_a_file_that_may_hold_secrets_is_never_selected(path: str):
    sel = select_files(parse_unified_diff(DIFF + _changed(path)))
    assert [f.path for f in sel.reviewed] == ["application_sdk/storage/fetch.py"]
    assert sel.skipped == [(path, "may hold secrets: not sent to the model")]


def test_an_example_env_file_is_still_reviewed():
    sel = select_files(parse_unified_diff(_changed(".env.example")))
    assert [f.path for f in sel.reviewed] == [".env.example"]


RENAME_FROM_ENV = """\
diff --git a/.env b/application_sdk/settings.py
similarity index 80%
rename from .env
rename to application_sdk/settings.py
--- a/.env
+++ b/application_sdk/settings.py
@@ -1,2 +1,2 @@
-API_TOKEN=not-a-real-value
+API_TOKEN = None
 DEBUG=1
"""


def test_a_rename_from_a_file_that_may_hold_secrets_is_never_selected():
    """The diff of a rename away from `.env` still carries the deleted `.env`
    lines, so the source path is checked as well as the destination."""
    sel = select_files(parse_unified_diff(DIFF + RENAME_FROM_ENV))
    assert [f.path for f in sel.reviewed] == ["application_sdk/storage/fetch.py"]
    assert sel.skipped == [
        ("application_sdk/settings.py", "may hold secrets: not sent to the model")
    ]


def test_read_diff_refuses_a_file_that_may_hold_secrets(repo: Path):
    """`ws.diffs` holds every changed file, so a file selection skipped is still
    one name away from the model unless the tool refuses it too."""
    files = parse_unified_diff(DIFF + _changed(".env", 3))
    ws = Workspace(
        root=repo,
        head_text={},
        diffs={f.path: f for f in files},
        index=build_index(repo),
    )
    out = read_diff(ws, [".env", "application_sdk/storage/fetch.py"])
    assert "not available: may hold secrets" in out
    assert "line0" not in out
    assert "data = client.get(key)" in out


def test_read_diff_refuses_a_rename_from_a_file_that_may_hold_secrets(repo: Path):
    files = parse_unified_diff(RENAME_FROM_ENV)
    ws = Workspace(
        root=repo,
        head_text={},
        diffs={f.path: f for f in files},
        index=build_index(repo),
    )
    out = read_diff(ws, ["application_sdk/settings.py"])
    assert "not available: may hold secrets" in out
    assert "not-a-real-value" not in out


def test_the_last_state_block_in_a_comment_is_the_one_read():
    forged = PRState(reviewed_head="forged", round=1)
    real = PRState(reviewed_head="real", round=3)
    back = decode_state(f"title {forged.encode()} more text\n{real.encode()}")
    assert back.reviewed_head == "real" and back.round == 3


def test_a_finding_that_spells_out_a_state_block_cannot_reset_the_state():
    forged = PRState(reviewed_head="forged", round=1).encode()
    st = PRState(
        reviewed_head="real",
        round=3,
        findings=[
            Finding("p.py", 1, "high", "bug", f"t {forged}", f"b {forged}", "e"),
        ],
    )
    body = render_summary(RunResult("reviewed", mode="full", state=st))
    assert len(re.findall(findings_mod.STATE_MARKER + ":", body)) == 1
    back = decode_state(body)
    assert back.reviewed_head == "real" and back.round == 3


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0, 0.0])
def test_a_price_that_cannot_enforce_the_cap_is_refused(bad: float):
    assert validate(Config(price=Price(1.0, 0.1, 4.0))) == []
    for price in (Price(bad, 0.1, 4.0), Price(1.0, 0.1, bad)):
        [err] = validate(Config(price=price))
        assert "input_per_mtok / output_per_mtok must be set" in err


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0])
def test_a_cache_price_must_be_finite_and_not_negative(bad: float):
    for price in (Price(1.0, bad, 4.0), Price(1.0, 0.1, 4.0, cache_write_per_mtok=bad)):
        [err] = validate(Config(price=price))
        assert "cached_input_per_mtok / cache_write_per_mtok" in err


def test_a_cap_that_is_not_a_number_is_refused():
    [err] = validate(Config(price=Price(1.0, 0.1, 4.0), cap_usd_per_pr=math.nan))
    assert "cap_usd_per_pr" in err


def test_a_finding_is_never_placed_in_another_bundles_file(repo: Path):
    """`ws.diffs` holds every changed file. A path the model names from another
    bundle, with code that anchors there, is that bundle's to review."""
    files = parse_unified_diff(DIFF + _changed("application_sdk/other.py", 3))
    ws = Workspace(
        root=repo,
        head_text={},
        diffs={f.path: f for f in files},
        index=build_index(repo),
    )
    [mine] = [f for f in files if f.path == "application_sdk/storage/fetch.py"]
    bundle = bundle_mod.Bundle("storage", [mine])
    elsewhere = dict(COMMENT, path="application_sdk/other.py", existing_code="line1")
    placed = agent_mod.place(ws, bundle, elsewhere)
    assert placed is None or placed.path != "application_sdk/other.py"
    # Its own file still places.
    own = agent_mod.place(ws, bundle, COMMENT)
    assert own is not None and own.path == "application_sdk/storage/fetch.py"
    assert own.line
