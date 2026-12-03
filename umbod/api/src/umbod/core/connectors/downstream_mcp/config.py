from umbod.config.base import ConfigModel


class ConnectorSecurityConfig(ConfigModel):
    configuration_secret: str = ""
    approval_state_key: str = ""
