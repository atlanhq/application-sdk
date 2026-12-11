# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class AssetSelectionGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "asset-selection"
    argo_package_name = "@atlan/asset-selection"
    argo_template_name = "atlan-asset-selection"
    app_service_url = "http://asset-selection.asset-selection-app.svc.cluster.local"
