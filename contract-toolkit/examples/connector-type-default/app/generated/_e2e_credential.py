# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import Field


class ConnectorTypeDefaultCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="pat", alias="authType")
    host: str = Field(alias="host")
    port: int = Field(default=8443, alias="port")
    password: str = Field(default="", alias="password")


class ConnectorTypeDefaultAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="pat", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-connector-type-default", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
