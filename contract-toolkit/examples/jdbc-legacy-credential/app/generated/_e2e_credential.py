# Generated from contract/app.pkl via contract-toolkit. DO NOT EDIT.
# Regenerate with: pkl eval -m . contract/app.pkl
from application_sdk.testing.e2e.credential import CredentialBody
from pydantic import Field


class JdbcLegacyCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    host: str = Field(alias="host")
    port: int = Field(default=5432, alias="port")
    database: str = Field(alias="database")
    options: str = Field(default="", alias="options")
    username: str = Field(default="", alias="username")
    password: str = Field(default="", alias="password")


class JdbcLegacyAgentCredentialBody(CredentialBody):
    name: str = Field(alias="name")
    auth_type: str = Field(default="basic", alias="authType")
    connector_config_name: str = Field(
        default="atlan-connectors-jdbc-legacy", alias="connectorConfigName"
    )
    extra: dict = Field(default_factory=dict, alias="extra")
