"""Helpers shared by the storage binding unit tests.

Shared by ``test_binding.py``, ``test_binding_s3.py``,
``test_binding_azure.py`` and ``test_binding_gcs.py``: the Dapr component
writer and the autouse fixture that clears the AWS region env vars before
every test.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml


def _write_component(
    tmp_path: Path, name: str, binding_type: str, metadata: dict
) -> Path:
    """Write a Dapr component YAML and return the components dir."""
    components_dir = tmp_path / "components"
    components_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "apiVersion": "dapr.io/v1alpha1",
        "kind": "Component",
        "metadata": {"name": name},
        "spec": {
            "type": binding_type,
            "metadata": [{"name": k, "value": v} for k, v in metadata.items()],
        },
    }
    (components_dir / f"{name}.yaml").write_text(yaml.dump(doc))
    return components_dir


# ---------------------------------------------------------------------------
# Module-level env isolation
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_aws_region_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear AWS_REGION / AWS_DEFAULT_REGION before every test in this module.

    _build_s3_config now reads these env vars as a fallback, so any test that
    asserts on the absence of aws_region would fail on machines (or CI pods)
    that have either var exported.  Per-test @patch.dict decorators still work
    because they run after this fixture clears the slate.
    """
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
