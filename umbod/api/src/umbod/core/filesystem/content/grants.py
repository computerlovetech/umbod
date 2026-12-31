import base64
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import AwareDatetime, ConfigDict, Field

from umbod.core.callers import CallerSnapshot
from umbod.proxies import Model

from ..authorization.binding import ManagedBinding, TransferAuthority
from ..authorization.managed import FilesystemCaller, ManagedFilesystemCaller
from ..models import NodeId

_LIFETIME = timedelta(seconds=300)
_PURPOSE = b"umbod/filesystem/download/GET/v1"
_NONCE_SIZE = 12


class InvalidDownloadGrant(ValueError):
    pass


@dataclass(frozen=True)
class IssuedDownload:
    token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class VerifiedDownload:
    snapshot: CallerSnapshot | ManagedBinding = field(repr=False)
    revision: int

    def resolve(self, authority: TransferAuthority) -> FilesystemCaller:
        if isinstance(self.snapshot, ManagedBinding):
            return self.snapshot.resolve(authority.registry, authority.issuer)
        return self.snapshot


class _Claims(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    snapshot: CallerSnapshot | ManagedBinding = Field(repr=False)
    revision: int = Field(ge=1)
    issued_at: AwareDatetime
    expires_at: AwareDatetime


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class DownloadGrants:
    def __init__(self, secret: str, clock: Callable[[], datetime]) -> None:
        if not secret.strip():
            raise ValueError("Missing download key")
        derivation = HKDF(algorithm=SHA256(), length=32, salt=None, info=_PURPOSE)
        self._cipher = AESGCM(derivation.derive(secret.encode()))
        self._clock = clock

    @classmethod
    def production(cls, secret: str) -> "DownloadGrants":
        return cls(secret, _utc_now)

    def issue(self, snapshot: FilesystemCaller, node_id: NodeId, revision: int) -> IssuedDownload:
        now = self._clock()
        if not isinstance(snapshot, (ManagedFilesystemCaller, CallerSnapshot)):
            raise InvalidDownloadGrant()
        binding = ManagedBinding.capture(snapshot) if isinstance(snapshot, ManagedFilesystemCaller) else snapshot
        claims = _Claims(snapshot=binding, revision=revision, issued_at=now, expires_at=now + _LIFETIME)
        nonce = token_bytes(_NONCE_SIZE)
        encrypted = self._cipher.encrypt(nonce, claims.model_dump_json().encode(), _PURPOSE + node_id.bytes)
        return IssuedDownload(token=_encode(nonce + encrypted), expires_at=claims.expires_at)

    def verify(self, token: str, node_id: NodeId) -> VerifiedDownload:
        try:
            raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            if _encode(raw) != token:
                raise InvalidDownloadGrant()
            payload = self._cipher.decrypt(raw[:_NONCE_SIZE], raw[_NONCE_SIZE:], _PURPOSE + node_id.bytes)
            claims = _Claims.model_validate_json(payload)
        except (InvalidTag, ValueError, OverflowError):
            raise InvalidDownloadGrant() from None
        if claims.expires_at - claims.issued_at != _LIFETIME:
            raise InvalidDownloadGrant()
        if not claims.issued_at <= self._clock() < claims.expires_at:
            raise InvalidDownloadGrant()
        return VerifiedDownload(snapshot=claims.snapshot, revision=claims.revision)
