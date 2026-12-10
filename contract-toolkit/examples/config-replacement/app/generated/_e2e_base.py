# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class ConfigReplacementGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "config-replacement"
    argo_package_name = "@atlan/config-replacement"
    argo_template_name = "atlan-config-replacement"
    app_service_url = (
        "http://config-replacement.config-replacement-app.svc.cluster.local"
    )
    connection_type = "config-replacement"
    connection_category = "bi"
