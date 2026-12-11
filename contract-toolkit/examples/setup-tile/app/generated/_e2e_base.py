# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class SetupTileGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "setup-tile"
    argo_package_name = "@atlan/setup-tile"
    argo_template_name = "atlan-setup-tile"
    app_service_url = "http://setup-tile.setup-tile-app.svc.cluster.local"
    connection_type = "openlineage"
    connection_category = "elt"
