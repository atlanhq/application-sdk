"""K004: bundles that build entrypoints with a function, or from system contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.generated_freshness import _missing_app_outputs

_AMENDS = 'amends "@app-contract-toolkit/App.pkl"\n'
_FUNCTION_BUNDLE = (
    _AMENDS + "local function ep(n: String, c: Typed): Entrypoint = new {\n"
    "  name = n\n  contract = c\n}\n"
    'entrypoints {\n  ep("export", Export)\n  (ep("import-all", Import)) {\n'
    "    e2eOverrides { }\n  }\n}\n"
)
_ATLAN_YAML = "name: demo\nentrypoints:\n- name: export\n- name: import-all\n"
_SYSTEM = _AMENDS + 'type = "system"\ninputs {\n  ["a"] = new StringField {}\n}\n'


def _bundle(
    contract: str = "Worker", imports: str = 'import "worker.pkl" as Worker'
) -> str:
    return (
        _AMENDS + f'{imports}\ntype = "system"\nentrypoints {{\n'
        f'  new Entrypoint {{\n    name = "worker"\n    contract = {contract}\n  }}\n}}\n'
    )


def _missing(root: Path, files: dict[str, str]) -> list[str]:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return [path for path, _ in _missing_app_outputs(root, files["contract/app.pkl"])]


def test_function_built_entrypoints_are_named_by_atlan_yaml(tmp_path: Path) -> None:
    files = {
        "contract/app.pkl": _FUNCTION_BUNDLE,
        "atlan.yaml": _ATLAN_YAML,
        "app/generated/export/manifest.json": "{}",
        "app/generated/export/_input.py": "",
        "app/generated/import-all/manifest.json": "{}",
        "app/generated/import_all/_input.py": "",
    }
    assert _missing(tmp_path, files) == []


def test_function_built_entrypoint_never_generated_still_fires(tmp_path: Path) -> None:
    files = {
        "contract/app.pkl": _FUNCTION_BUNDLE,
        "atlan.yaml": _ATLAN_YAML,
        "app/generated/export/manifest.json": "{}",
        "app/generated/export/_input.py": "",
    }
    assert _missing(tmp_path, files) == [
        "app/generated/import-all/manifest.json",
        "app/generated/import_all/_input.py",
    ]


@pytest.mark.parametrize("stale_root_outputs", [False, True])
@pytest.mark.parametrize(
    "rendered",
    [
        "name: demo\n",
        "entrypoints: []\n",
        "entrypoints:\n- title: Export\n",
        "entrypoints: [\n",
        None,
    ],
)
def test_function_bundle_with_no_rendered_names_still_fires(
    tmp_path: Path, rendered: str | None, stale_root_outputs: bool
) -> None:
    files = {"contract/app.pkl": _FUNCTION_BUNDLE}
    if stale_root_outputs:
        files |= {"app/generated/manifest.json": "{}", "app/generated/_input.py": ""}
    if rendered is not None:
        files["atlan.yaml"] = rendered
    assert _missing(tmp_path, files) == [
        "app/generated/<entrypoint>/manifest.json",
        "app/generated/<entrypoint>/_input.py",
    ]


def test_single_entrypoint_contract_ignores_atlan_yaml_names(tmp_path: Path) -> None:
    files = {
        "contract/app.pkl": _AMENDS + 'name = "demo"\n',
        "atlan.yaml": _ATLAN_YAML,
    }
    assert "app/generated/manifest.json" in _missing(tmp_path, files)


def test_system_sub_contract_without_ui_needs_no_manifest(tmp_path: Path) -> None:
    files = {
        "contract/app.pkl": _bundle(),
        "contract/worker.pkl": _SYSTEM,
        "app/generated/worker/_input.py": "",
    }
    assert _missing(tmp_path, files) == []


def test_system_sub_contract_still_needs_its_input_model(tmp_path: Path) -> None:
    files = {"contract/app.pkl": _bundle(), "contract/worker.pkl": _SYSTEM}
    assert _missing(tmp_path, files) == ["app/generated/worker/_input.py"]


@pytest.mark.parametrize(
    ("app", "worker"),
    [
        pytest.param(_bundle(), _SYSTEM + "uiConfig = new UIConfig {}\n", id="has-ui"),
        pytest.param(
            _bundle(),
            _SYSTEM + "uiConfig = if (enabled) new UIConfig {} else null\n",
            id="has-ui-conditionally",
        ),
        pytest.param(_bundle(), _AMENDS + 'type = "utility"\n', id="not-system"),
        pytest.param(
            _bundle(),
            _AMENDS + 'longDescription = """\n  type = "system"\n  """\n',
            id="system-only-in-a-string",
        ),
        pytest.param(
            _bundle(), 'amends "base.pkl"\ntype = "system"\n', id="indirect-amends"
        ),
        pytest.param(_bundle("(Worker) { }"), _SYSTEM, id="amended-contract"),
        pytest.param(_bundle(imports=""), _SYSTEM, id="unresolved-import"),
        pytest.param(
            _bundle(imports='// import "worker.pkl" as Worker'), _SYSTEM, id="commented"
        ),
    ],
)
def test_entrypoint_that_may_have_a_manifest_still_fires(
    tmp_path: Path, app: str, worker: str
) -> None:
    files = {
        "contract/app.pkl": app,
        "contract/worker.pkl": worker,
        "app/generated/worker/_input.py": "",
    }
    assert _missing(tmp_path, files) == ["app/generated/worker/manifest.json"]


@pytest.mark.parametrize("example", ["marketplaceCard = false", 'type = "system"'])
def test_setting_shown_inside_a_string_does_not_hide_the_tile(
    tmp_path: Path, example: str
) -> None:
    app = (
        _AMENDS + f'longDescription = """\n  {example}\n  """\n'
        'entrypoints {\n  new Entrypoint {\n    name = "sync"\n  }\n}\n'
    )
    assert _missing(tmp_path, {"contract/app.pkl": app}) == [
        "app/generated/sync/manifest.json",
        "app/generated/sync/_input.py",
    ]
