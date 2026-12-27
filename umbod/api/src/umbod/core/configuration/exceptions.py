class ConnectorConfigurationError(Exception):
    pass


class ConnectorConfigurationSecretUnavailableError(ConnectorConfigurationError):
    pass


class ConnectorConfigurationDecryptionError(ConnectorConfigurationError):
    pass
