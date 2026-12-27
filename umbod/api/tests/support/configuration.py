from umbod.config import AppConfig, InMemoryConnectorStoreConfig, load_app_config_without_env_file
from umbod.core.configuration.exceptions import (
    ConnectorConfigurationDecryptionError,
    ConnectorConfigurationSecretUnavailableError,
)


def in_memory_app_settings() -> AppConfig:
    settings = load_app_config_without_env_file()
    return AppConfig.model_validate({
        **settings.model_dump(),
        "connector_store": InMemoryConnectorStoreConfig(),
        "personal_connections": settings.personal_connections.model_copy(update={"oauth_enabled": False}),
    })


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
