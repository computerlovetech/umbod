from pathlib import Path

from key_value.aio.protocols import AsyncKeyValue

from umbod.infrastructure import create_encrypted_file_key_value
from umbod.mcp.settings import OIDCOAuthStorageSettings


class MCPOAuthClientStorageFactory:
    def create(self, settings: OIDCOAuthStorageSettings) -> AsyncKeyValue:
        return create_encrypted_file_key_value(
            Path(settings.directory),
            settings.encryption_key,
            require_encrypted_entries=False,
        )
