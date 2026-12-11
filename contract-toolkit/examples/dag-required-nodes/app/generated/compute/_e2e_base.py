# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class ComputeGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "dag-required-nodes"
    argo_package_name = "@atlan/dag-required-nodes"
    argo_template_name = "atlan-dag-required-nodes"
    app_service_url = (
        "http://dag-required-nodes.dag-required-nodes-app.svc.cluster.local"
    )
    connector_config_name = "atlan-connectors-dag-required-nodes"
    # This entrypoint's own manifest. Without it the harness reads the
    # single-entrypoint default (app/generated/manifest.json), which a bundle
    # does not have, and fails with ManifestFileNotFoundError.
    manifest_path = "app/generated/compute/manifest.json"
    # Sent as metadata.entrypoint on the AE submit so Automation Engine
    # fetches THIS entrypoint's manifest from the deployed pod. A bare fetch
    # 404s "No manifest available" on a multi-entrypoint app.
    entrypoint = "compute"
    # This entrypoint's DAG has no extract or publish step and one node,
    # which must succeed for the run to pass.
    required_dag_nodes = ("compute",)
    expect_connection = False
    require_nonempty_assets = False
    expect_lineage = False
