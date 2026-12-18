from umbod.proxies import Model


class EncryptedConnectorConfiguration(Model):
    connector_id: str
    ciphertext: str


class ConnectorConfigurationResult(Model):
    accepted: bool
