# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class ExtractClonesGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "extract-clones"
    argo_package_name = "@atlan/extract-clones"
    argo_template_name = "atlan-extract-clones"
    app_service_url = "http://extract-clones.extract-clones-app.svc.cluster.local"
