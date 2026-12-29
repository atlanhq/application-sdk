# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import Field


class EventTileCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="atlan_api_key", alias="authType")
    host: str = Field(default="", alias="host")
    port: int = Field(default=443, alias="port")


class EventTileAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="atlan_api_key", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-event-tile", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
