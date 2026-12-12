from pathlib import Path

import pytest

from conformance.suite.checks.preflight._common import build_registry
from conformance.suite.checks.preflight._lifetime import scan


def findings(tmp_path: Path, body: str, imports: str = ""):
    source = tmp_path / "handler.py"
    source.write_text(
        "from application_sdk.handler import Handler\n"
        + imports
        + "\nclass H(Handler):\n    async def preflight_check(self, input):\n"
        + "\n".join("        " + line for line in body.splitlines())
    )
    return scan(build_registry([source], tmp_path))


@pytest.mark.parametrize(
    "call",
    [
        "time.sleep(3)",
        "requests.get('https://example.invalid')",
        "pyodbc.connect('synthetic')",
    ],
)
def test_blocking_source_calls(tmp_path, call):
    assert "F011" in {
        f.rule_id for f in findings(tmp_path, call, "import time, requests, pyodbc\n")
    }


def test_unrelated_method_named_get(tmp_path):
    assert not findings(tmp_path, "return input.metadata.get('scope')")


def test_thread_requires_outer_deadline(tmp_path):
    assert "F011" in {
        f.rule_id
        for f in findings(
            tmp_path, "await asyncio.to_thread(probe)", "import asyncio\n"
        )
    }


def test_bounded_thread_is_valid(tmp_path):
    assert not findings(
        tmp_path,
        "await asyncio.wait_for(asyncio.to_thread(probe), timeout=input.timeout_seconds)",
        "import asyncio\n",
    )


def test_async_timeout_context_is_valid(tmp_path):
    assert not findings(
        tmp_path,
        "async with asyncio.timeout(input.timeout_seconds):\n    await asyncio.to_thread(probe)",
        "import asyncio\n",
    )


@pytest.mark.parametrize(
    "expr", ["max(input.timeout_seconds, 120)", "input.timeout_seconds + 5"]
)
def test_budget_enlargement(tmp_path, expr):
    assert "F012" in {
        f.rule_id for f in findings(tmp_path, f"await probe(timeout={expr})")
    }


def test_budget_headroom(tmp_path):
    assert not findings(tmp_path, "await probe(timeout=min(input.timeout_seconds, 5))")


def test_blocking_cleanup(tmp_path):
    result = findings(
        tmp_path, "try:\n    await probe()\nfinally:\n    engine.dispose()"
    )
    assert "F013" in {f.rule_id for f in result}


def test_bounded_cleanup_off_loop(tmp_path):
    assert not findings(
        tmp_path,
        "try:\n    await probe()\nfinally:\n    await asyncio.wait_for(asyncio.to_thread(engine.dispose), timeout=1)",
        "import asyncio\n",
    )


def test_exception_exposed_in_preflight_message(tmp_path):
    result = findings(
        tmp_path,
        'try:\n    await probe()\nexcept Exception as exc:\n    return PreflightCheck(passed=False, message=f"Failed: {exc}")',
        "from application_sdk.handler.contracts import PreflightCheck\n",
    )
    assert "F014" in {f.rule_id for f in result}


def test_redacted_exception_message(tmp_path):
    assert not findings(
        tmp_path,
        "try:\n    await probe()\nexcept Exception as exc:\n    return PreflightCheck(passed=False, message=redact_secrets(str(exc)))",
        "from application_sdk.handler.contracts import PreflightCheck\nfrom application_sdk.errors.base import redact_secrets\n",
    )


def test_renamed_gate_helper_is_upgrade_warning(tmp_path):
    result = findings(
        tmp_path,
        "return resolve_gate_attempts(2)",
        "from application_sdk.execution._temporal.preflight_gate import resolve_gate_attempts\n",
    )
    assert [f.rule_id for f in result] == ["F015"]
    assert "#3685" in result[0].message


@pytest.mark.parametrize(
    "name",
    [
        "CLASSIFICATION_GATE_BROKEN",
        "CLASSIFICATION_SOURCE_UNVERIFIABLE",
        "GATE_RETRY",
        "UNVERIFIABLE_CHECK_NAME",
    ],
)
def test_alias_the_sdk_removed_does_not_fire(tmp_path, name):
    """FND-4111 removed these; the import already fails, so F015 stays quiet."""
    assert not findings(
        tmp_path,
        f"return {name}",
        f"from application_sdk.execution._temporal.preflight_gate import {name}\n",
    )


def test_inert_env_override_is_not_checked(tmp_path):
    """The env half retired: the worker's removed-env-var warning covers it."""
    assert not findings(
        tmp_path, 'return os.getenv("ATLAN_PREFLIGHT_GATE_MODE")', "import os\n"
    )


def test_documenting_removed_name_does_not_fire(tmp_path):
    assert not findings(
        tmp_path, 'message = "ATLAN_PREFLIGHT_GATE_MODE is obsolete"\nreturn message'
    )


def test_eager_thread_argument_runs_on_loop(tmp_path):
    assert "F013" in {
        f.rule_id
        for f in findings(
            tmp_path,
            "await asyncio.to_thread(probe, resource.close())",
            "import asyncio\n",
        )
    }


def test_sync_helper_blocks_loop(tmp_path):
    assert "F011" in {
        f.rule_id
        for f in findings(
            tmp_path, "probe()", "import time\ndef probe():\n    time.sleep(5)\n"
        )
    }


@pytest.mark.parametrize(
    "prefix", ['token = "synthetic"', 'def unused():\n    token = "synthetic"']
)
def test_unrelated_credential_names_do_not_flag_traceback(tmp_path, prefix):
    rows = findings(
        tmp_path,
        prefix
        + '\ntry:\n    await probe()\nexcept Exception as exc:\n    logger.exception("failed")',
    )
    assert "F014" not in {row.rule_id for row in rows}


@pytest.mark.parametrize(
    "body",
    [
        'token = "synthetic"\ntry:\n    await probe(token)\nexcept Exception as exc:\n    logger.exception("failed")',
        'try:\n    await probe()\nexcept Exception as exc:\n    logger.exception("failed: %s", token)',
    ],
)
def test_traceback_credential_reads_remain_visible(tmp_path, body):
    assert "F014" in {row.rule_id for row in findings(tmp_path, body)}


def test_other_except_branch_does_not_taint_traceback(tmp_path):
    rows = findings(
        tmp_path,
        'try:\n    await probe()\nexcept ValueError:\n    consume(token)\nexcept Exception as exc:\n    logger.exception("failed")',
    )
    assert "F014" not in {row.rule_id for row in rows}


_SDK_RUN_IN_THREAD = "from application_sdk.execution.heartbeat import run_in_thread\n"


@pytest.mark.parametrize(
    "offload",
    [
        "self.run_in_thread(probe)",
        "self.task_context.run_in_thread(probe)",
        "run_in_thread(probe)",
    ],
)
def test_run_in_thread_requires_outer_deadline(tmp_path, offload):
    assert "F011" in {
        f.rule_id
        for f in findings(
            tmp_path, f"await {offload}", "import asyncio\n" + _SDK_RUN_IN_THREAD
        )
    }


@pytest.mark.parametrize(
    "offload",
    [
        "self.run_in_thread(probe)",
        "self.task_context.run_in_thread(probe)",
        "run_in_thread(probe)",
    ],
)
@pytest.mark.parametrize(
    "template",
    [
        "await asyncio.wait_for({offload}, timeout=input.timeout_seconds)",
        "async with asyncio.timeout(input.timeout_seconds):\n    await {offload}",
    ],
)
def test_bounded_run_in_thread_is_valid(tmp_path, offload, template):
    assert not findings(
        tmp_path,
        template.format(offload=offload),
        "import asyncio\n" + _SDK_RUN_IN_THREAD,
    )


def test_module_attribute_run_in_thread_requires_outer_deadline(tmp_path):
    assert "F011" in {
        f.rule_id
        for f in findings(
            tmp_path,
            "await heartbeat.run_in_thread(probe)",
            "import asyncio\nfrom application_sdk.execution import heartbeat\n",
        )
    }


def test_aliased_sdk_run_in_thread_requires_outer_deadline(tmp_path):
    assert "F011" in {
        f.rule_id
        for f in findings(
            tmp_path,
            "await offload(probe)",
            "import asyncio\n"
            "from application_sdk.execution.heartbeat import run_in_thread as offload\n",
        )
    }


def test_unrelated_bare_run_in_thread_is_not_an_executor(tmp_path):
    assert not findings(
        tmp_path,
        "await run_in_thread(probe)",
        "from somewhere_else import run_in_thread\n",
    )


@pytest.mark.parametrize(
    ("offload", "imports"),
    [
        (
            "run_in_thread(probe, offload_timeout=input.timeout_seconds)",
            _SDK_RUN_IN_THREAD,
        ),
        (
            "heartbeat.run_in_thread(probe, offload_timeout=remaining)",
            "from application_sdk.execution import heartbeat\n",
        ),
        (
            "offload(probe, offload_timeout=5)",
            "from application_sdk.execution.heartbeat import run_in_thread as offload\n",
        ),
    ],
)
def test_run_in_thread_with_its_own_deadline_is_valid(tmp_path, offload, imports):
    """FND-4109: the SDK-native fix — ``offload_timeout=`` is a recognised deadline."""
    assert "F011" not in {
        f.rule_id for f in findings(tmp_path, f"await {offload}", imports)
    }


@pytest.mark.parametrize(
    ("offload", "imports"),
    [
        # The App / TaskContext wrappers pass every keyword to the callable.
        ("self.run_in_thread(probe, offload_timeout=5)", ""),
        ("self.task_context.run_in_thread(probe, offload_timeout=5)", ""),
        # An explicit ``None`` is no deadline.
        ("run_in_thread(probe, offload_timeout=None)", _SDK_RUN_IN_THREAD),
        # A callable's own ``timeout=`` reaches the callable, not the wait.
        ("run_in_thread(probe, timeout=5)", _SDK_RUN_IN_THREAD),
        # Someone else's run_in_thread is not the SDK's deadline.
        (
            "asyncio.to_thread(probe, offload_timeout=5)",
            "import asyncio\n",
        ),
    ],
)
def test_offload_timeout_only_counts_on_the_sdk_function(tmp_path, offload, imports):
    assert "F011" in {
        f.rule_id for f in findings(tmp_path, f"await {offload}", imports)
    }
