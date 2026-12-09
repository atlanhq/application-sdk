# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class HideWhenGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "hide-when"
    argo_package_name = "@atlan/hide-when"
    argo_template_name = "atlan-hide-when"
    app_service_url = "http://hide-when.hide-when-app.svc.cluster.local"
