# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class CredentialFormDefaultGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "credential-form-default"
    argo_package_name = "@atlan/credential-form-default"
    argo_template_name = "atlan-credential-form-default"
    app_service_url = (
        "http://credential-form-default.credential-form-default-app.svc.cluster.local"
    )
    connection_type = "api"
    connection_category = "API"
