from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from key_value.aio.errors import CorruptedDataError
from key_value.aio.protocols import AsyncKeyValue
from key_value.aio.stores.filetree import (
    FileTreeStore,
    FileTreeV1CollectionSanitizationStrategy,
    FileTreeV1KeySanitizationStrategy,
)
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper


class _StrictFernetEncryptionWrapper(FernetEncryptionWrapper):
    def _decrypt_value(self, value: object) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise CorruptedDataError("Expected a FileTree entry object")
        version = value.get("__encryption_version__")
        if (
            set(value) != {"__encrypted_data__", "__encryption_version__"}
            or type(version) is not int
            or version != self.encryption_version
        ):
            raise CorruptedDataError("Expected an encrypted FileTree entry")
        return super()._decrypt_value(value)


def create_encrypted_file_key_value(
    directory: Path, encryption_key: str, *, require_encrypted_entries: bool
) -> AsyncKeyValue:
    directory.mkdir(parents=True, exist_ok=True)
    file_store = FileTreeStore(
        data_directory=directory,
        key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(directory),
        collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(
            directory
        ),
    )
    wrapper = (
        _StrictFernetEncryptionWrapper
        if require_encrypted_entries
        else FernetEncryptionWrapper
    )
    return wrapper(
        key_value=file_store,
        fernet=Fernet(encryption_key.encode()),
        raise_on_decryption_error=require_encrypted_entries,
    )
