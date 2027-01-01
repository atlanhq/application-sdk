# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e import BaseE2ETest


class EventTileGeneratedE2EBase(BaseE2ETest):
    connector_short_name = "event-tile"
    argo_package_name = "@atlan/event-tile"
    argo_template_name = "atlan-event-tile"
    app_service_url = "http://event-tile.event-tile-app.svc.cluster.local"
    connection_type = "airflow"
    connection_category = "elt"
