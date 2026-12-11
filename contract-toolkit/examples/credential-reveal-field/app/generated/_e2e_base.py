# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class CredentialRevealFieldGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "credential-reveal-field"
    argo_package_name = "@atlan/credential-reveal-field"
    argo_template_name = "atlan-credential-reveal-field"
    app_service_url = (
        "http://credential-reveal-field.credential-reveal-field-app.svc.cluster.local"
    )
    connection_type = "api"
    connection_category = "API"
