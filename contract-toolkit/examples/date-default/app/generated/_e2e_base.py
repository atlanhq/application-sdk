# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class DateDefaultGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "date-default"
    argo_package_name = "@atlan/date-default"
    argo_template_name = "atlan-date-default"
    app_service_url = "http://date-default.date-default-app.svc.cluster.local"
