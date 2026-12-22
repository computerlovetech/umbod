import base64
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_bytes
from struct import Struct
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_EPOCH = datetime.min.replace(tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_POSITION = Struct(">QQQ")
_NONCE_SIZE = 12
_TAG_SIZE = 16
_TOKEN_SIZE = 4 * ((_NONCE_SIZE + _POSITION.size + _TAG_SIZE + 2) // 3)


class InvalidCursor(ValueError):
    pass


class CursorBinding(Protocol):
    def binding(self) -> bytes: ...


@dataclass(frozen=True)
class Position:
    sequence: int
    anchor: datetime
    floor: datetime


class CursorCodec:
    def __init__(self, key: str) -> None:
        if not key:
            raise ValueError("Missing event cursor key")
        derivation = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"umbod/filesystem/events/cursor/v1")
        self._cipher = AESGCM(derivation.derive(key.encode()))

    def encode(self, subscription: CursorBinding, position: Position) -> str:
        payload = _POSITION.pack(
            position.sequence,
            (position.anchor - _EPOCH) // _MICROSECOND,
            (position.floor - _EPOCH) // _MICROSECOND,
        )
        nonce = token_bytes(_NONCE_SIZE)
        encrypted = self._cipher.encrypt(nonce, payload, subscription.binding())
        return base64.urlsafe_b64encode(nonce + encrypted).decode()

    def decode(self, subscription: CursorBinding, cursor: str) -> Position:
        if len(cursor) != _TOKEN_SIZE:
            raise InvalidCursor()
        try:
            raw = base64.urlsafe_b64decode(cursor)
            if base64.urlsafe_b64encode(raw).decode() != cursor:
                raise InvalidCursor()
            payload = self._cipher.decrypt(raw[:_NONCE_SIZE], raw[_NONCE_SIZE:], subscription.binding())
            sequence, anchor, floor = _POSITION.unpack(payload)
            return Position(sequence, _EPOCH + anchor * _MICROSECOND, _EPOCH + floor * _MICROSECOND)
        except (InvalidTag, ValueError, OverflowError):
            raise InvalidCursor() from None
