import base64
import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from key_value.aio.stores.base import BaseStore, ManagedEntry
from pydantic import JsonValue, TypeAdapter

from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure.key_value.webhook_records import WebhookRecord, WebhookRecords

_VALUE = TypeAdapter(dict[str, JsonValue])
_NO_EXPIRY = 2**63 - 1


def _address(collection: str, key: str) -> str:
    return hashlib.sha256(json.dumps([collection, key]).encode()).hexdigest()


def _binding(address: str, expires_us: int) -> bytes:
    return f"{address}:{expires_us}".encode()


class _EncryptedWebhookStore(BaseStore):
    def __init__(self, runtime: PersistenceRuntime, *, encryption_key: str) -> None:
        super().__init__(stable_api=True)
        if not encryption_key:
            raise ValueError("Webhook encryption requires a shared secret")
        self._cipher = AESGCM(hmac.digest(encryption_key.encode(), b"umbod:webhooks:v1", "sha256"))
        self._records = WebhookRecords(runtime.database)
        self._readiness = runtime.readiness

    async def _setup(self) -> None:
        await self._readiness.ensure_ready()

    async def _get_managed_entry(self, *, collection: str, key: str) -> ManagedEntry | None:
        record = await self._records.find(_address(collection, key))
        if record is None:
            return None
        data = base64.b64decode(record.ciphertext, validate=True)
        binding = _binding(record.address, record.expires_us)
        plaintext = self._cipher.decrypt(data[:12], data[12:], binding)
        return ManagedEntry(
            value=_VALUE.validate_json(plaintext),
            expires_at=None if record.expires_us == _NO_EXPIRY else datetime.fromtimestamp(
                record.expires_us / 1_000_000, UTC
            ),
        )

    async def _put_managed_entry(
        self, *, collection: str, key: str, managed_entry: ManagedEntry
    ) -> None:
        address = _address(collection, key)
        expires_at = managed_entry.expires_at
        expires_us = _NO_EXPIRY if expires_at is None else round(expires_at.timestamp() * 1_000_000)
        plaintext = json.dumps(dict(managed_entry.value), allow_nan=False).encode()
        nonce = secrets.token_bytes(12)
        sealed = self._cipher.encrypt(nonce, plaintext, _binding(address, expires_us))
        await self._records.replace(WebhookRecord(
            address=address,
            expires_us=expires_us,
            ciphertext=base64.b64encode(nonce + sealed).decode(),
        ))

    async def _delete_managed_entry(self, *, key: str, collection: str) -> bool:
        return await self._records.delete(_address(collection, key))
