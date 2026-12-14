# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class LineageMinerGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "lineage-miner"
    argo_package_name = "@atlan/lineage-miner"
    argo_template_name = "atlan-lineage-miner"
    app_service_url = "http://lineage-miner.lineage-miner-app.svc.cluster.local"
    connection_type = "trino"
    connection_category = "database"
