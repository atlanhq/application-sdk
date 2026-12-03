"""``--resync`` drops tests.yaml keys for inputs the reusable no longer reads.

Kept apart from test_bootstrap_extract.py, which is at the test-module line cap.
"""

from __future__ import annotations

from conformance.bootstrap.extract import (
    unpreserved_declarations,
    unpreserved_tests_yaml_declarations,
)
from conformance.bootstrap.render import render


def test_resync_drops_the_retired_agent_name_override() -> None:
    """A tests.yaml rendered before FND-5743 still resyncs.

    The template used to declare an ``agent_name_override`` dispatch input and
    forward it as ``agent-name-override``; the reusable has ignored that input
    since 2026-07-14. Without the carve-out the key-set guard reads both as
    per-repo declarations and refuses the resync, so the dead field could never
    leave the fleet.
    """
    canonical = render("tests.yaml", app_name="widget")
    old = canonical.replace(
        "      run_e2e:\n",
        "      agent_name_override:\n"
        "        description: |\n"
        "          Override agent-name for the e2e job (default ci-<run_id>).\n"
        "        required: false\n"
        '        default: ""\n'
        "        type: string\n"
        "      run_e2e:\n",
        1,
    ).replace(
        "      base-image-ref: ${{ inputs.base_image_ref }}\n",
        "      base-image-ref: ${{ inputs.base_image_ref }}\n"
        "      agent-name-override: ${{ inputs.agent_name_override }}\n",
    )
    assert unpreserved_declarations(old, canonical) == [
        "agent_name_override",
        "agent-name-override",
    ]
    assert unpreserved_tests_yaml_declarations(old, canonical) == []


def test_resync_still_refuses_a_custom_job_with_the_retired_name() -> None:
    """The drop is by location: a job keyed ``agent-name-override`` is not the
    retired passthrough, so the refusal keeps it instead of resync deleting it.
    """
    canonical = render("tests.yaml", app_name="widget")
    custom = canonical.rstrip("\n") + (
        "\n\n  agent-name-override:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo custom\n"
    )
    dropped = unpreserved_tests_yaml_declarations(custom, canonical)
    assert "agent-name-override" in dropped
