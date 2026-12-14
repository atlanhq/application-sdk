# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class DeployFieldsGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "deploy-fields"
    argo_package_name = "@atlan/deploy-fields"
    argo_template_name = "atlan-deploy-fields"
    app_service_url = "http://deploy-fields.deploy-fields-app.svc.cluster.local"
