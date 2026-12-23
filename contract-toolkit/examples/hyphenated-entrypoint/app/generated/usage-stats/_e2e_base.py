# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class UsageStatsGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "hyphenated-entrypoint"
    argo_package_name = "@atlan/hyphenated-entrypoint"
    argo_template_name = "atlan-hyphenated-entrypoint"
    app_service_url = (
        "http://hyphenated-entrypoint.hyphenated-entrypoint-app.svc.cluster.local"
    )
    connector_config_name = "atlan-connectors-hyphenated-entrypoint"
    # This entrypoint's own manifest. Without it the harness reads the
    # single-entrypoint default (app/generated/manifest.json), which a bundle
    # does not have, and fails with ManifestFileNotFoundError.
    manifest_path = "app/generated/usage-stats/manifest.json"
    # Sent as metadata.entrypoint on the AE submit so Automation Engine
    # fetches THIS entrypoint's manifest from the deployed pod. A bare fetch
    # 404s "No manifest available" on a multi-entrypoint app.
    entrypoint = "usage-stats"
    # Derived from this entrypoint's pipeline, so the assertions match the
    # DAG that was generated rather than the crawler-shaped SDK defaults.
    required_dag_nodes = ("extract",)
    expect_connection = False
    require_nonempty_assets = False
    expect_lineage = False
