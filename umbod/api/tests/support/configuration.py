from umbod.config import AppConfig, InMemoryConnectorStoreConfig, load_app_config_without_env_file
from umbod.core.configuration.exceptions import (
    ConnectorConfigurationDecryptionError,
    ConnectorConfigurationSecretUnavailableError,
)
from umbod.proxies import Model


def in_memory_app_settings() -> AppConfig:
    settings = load_app_config_without_env_file()
    return AppConfig.model_validate({
        **settings.model_dump(),
        "connector_store": InMemoryConnectorStoreConfig(),
        "personal_connections": settings.personal_connections.model_copy(update={"oauth_enabled": False}),
    })


class InMemoryConnectorCurrentConfigurationStore:
    def __init__(self) -> None:
        self._configurations: dict[str, Model] = {}

    async def get_current_configuration(self, connector_id: str) -> Model | None:
        return self._configurations.get(connector_id)

    async def save_current_configuration(self, connector_id: str, configuration: Model) -> None:
        self._configurations[connector_id] = configuration

    async def delete_current_configuration(self, connector_id: str) -> None:
        self._configurations.pop(connector_id, None)


class PrefixedTestCipher:
    def encrypt(self, plaintext: str) -> str:
        return f'test-cipher:{plaintext}'

    def decrypt(self, ciphertext: str) -> str:
        prefix = 'test-cipher:'
        if not ciphertext.startswith(prefix):
            raise ConnectorConfigurationDecryptionError()
        return ciphertext.removeprefix(prefix)


class UnavailableConfigurationCipher:
    def encrypt(self, plaintext: str) -> str:
        raise ConnectorConfigurationSecretUnavailableError()

    def decrypt(self, ciphertext: str) -> str:
        raise ConnectorConfigurationSecretUnavailableError()
