# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import SQLAppE2ETest


class KeifuLineageGeneratedE2EBase(SQLAppE2ETest):
    connector_short_name = "keifu-lineage"
    argo_package_name = "@atlan/keifu-lineage"
    argo_template_name = "atlan-keifu-lineage"
    app_service_url = "http://keifu-lineage.keifu-lineage-app.svc.cluster.local"
    connection_type = "trino"
    connection_category = "database"
