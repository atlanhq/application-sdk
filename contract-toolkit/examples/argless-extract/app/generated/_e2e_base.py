# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class ArglessExtractGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "argless-extract"
    argo_package_name = "@atlan/argless-extract"
    argo_template_name = "atlan-argless-extract"
    app_service_url = "http://argless-extract.argless-extract-app.svc.cluster.local"
