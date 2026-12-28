from typing import TYPE_CHECKING

from umbod.infrastructure.key_value.factory import (
    create_inmemory_key_value_driver,
    create_request_cache,
)

if TYPE_CHECKING:
    from key_value.aio.protocols import AsyncKeyValue

    from umbod.core.persistence import PersistenceRuntime

__all__ = ["create_encrypted_webhook_store", "create_inmemory_key_value_driver", "create_request_cache"]


def create_encrypted_webhook_store(
    runtime: PersistenceRuntime, *, encryption_key: str
) -> AsyncKeyValue:
    from umbod.infrastructure.key_value.encrypted_webhooks import _EncryptedWebhookStore

    return _EncryptedWebhookStore(runtime, encryption_key=encryption_key)
