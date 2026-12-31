import re
from base64 import urlsafe_b64encode
from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest

from pydantic import SecretStr

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.credential_expiry import CredentialExpiry, is_expired
from umbod.core.groups import GroupInstance, GroupInstanceLookup
from umbod.core.identity.agent_target import AGENT_BEARER_PREFIX
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError

from .errors import (
    AgentCredentialConflict,
    AgentGroupNotFound,
    AgentNotFound,
    InvalidAgentCredential,
    InvalidAgentCredentialExpiry,
)
from .models import (
    AgentCredentialMetadata,
    AgentCredentialStatus,
    CreateAgent,
    DeleteAgentCredential,
    IssuedAgentCredential,
    PublicMcpAgentIdentity,
    RotateAgentCredential,
    StoredAgentCredential,
    UpdateAgent,
)
from .ports import (
    AgentCredentialClock,
    AgentCredentialGenerator,
    AgentCredentialStore,
)

_AGENT_SECRET_BYTES = 32
_BEARER_LENGTH = len(AGENT_BEARER_PREFIX) + 32 + 1 + 43
_AGENT_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
_BEARER_PATTERN = re.compile(
    rf"{AGENT_BEARER_PREFIX}({_AGENT_ID_PATTERN.pattern})_[A-Za-z0-9_-]{{43}}"
)


def _digest(bearer: str) -> str:
    return sha256(bearer.encode("ascii")).hexdigest()


def _checked_now(clock: AgentCredentialClock) -> datetime:
    now = clock.now()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Clock must return an aware datetime")
    return now


async def _require_memberships(
    groups: GroupInstanceLookup, memberships: tuple[GroupInstance, ...]
) -> None:
    for membership in memberships:
        group = await groups.find_group_instance(membership.group_id)
        if group != membership:
            raise AgentGroupNotFound("Agent group instance no longer exists")


def _visible_status(metadata: AgentCredentialMetadata, now: datetime) -> AgentCredentialMetadata:
    if metadata.status is AgentCredentialStatus.ACTIVE and is_expired(metadata.expires_at, now):
        return metadata.model_copy(update={"status": AgentCredentialStatus.EXPIRED})
    return metadata


class AgentCredentialVerifier:
    def __init__(
        self,
        groups: GroupInstanceLookup,
        store: AgentCredentialStore,
        clock: AgentCredentialClock,
    ) -> None:
        self._groups = groups
        self._store = store
        self._clock = clock

    async def verify_for_public_mcp(self, token: SecretStr) -> PublicMcpAgentIdentity:
        bearer = token.get_secret_value()
        if len(bearer) != _BEARER_LENGTH:
            raise InvalidAgentCredential()
        match = _BEARER_PATTERN.fullmatch(bearer)
        if match is None:
            raise InvalidAgentCredential()
        try:
            record = await self._store.find(match.group(1))
        except (PersistenceBusyError, PersistenceDecodingError):
            raise InvalidAgentCredential() from None
        if record is None or not compare_digest(record.digest, _digest(bearer)):
            raise InvalidAgentCredential()
        metadata = record.metadata
        if record.removed or metadata.status is not AgentCredentialStatus.ACTIVE:
            raise InvalidAgentCredential()
        try:
            await _require_memberships(self._groups, metadata.memberships)
        except (AgentGroupNotFound, PersistenceBusyError, PersistenceDecodingError):
            raise InvalidAgentCredential() from None
        if is_expired(metadata.expires_at, _checked_now(self._clock)):
            raise InvalidAgentCredential()
        return PublicMcpAgentIdentity(
            agent_id=metadata.agent_id,
            credential_id=metadata.credential_id,
        )


class AgentCredentialService:
    def __init__(
        self,
        access: AdministratorAccess,
        groups: GroupInstanceLookup,
        store: AgentCredentialStore,
        clock: AgentCredentialClock,
        generator: AgentCredentialGenerator,
    ) -> None:
        self._access = access
        self._groups = groups
        self._store = store
        self._clock = clock
        self._generator = generator
        self._verifier = AgentCredentialVerifier(groups, store, clock)

    async def create(
        self, principal: AdministratorPrincipal, request: CreateAgent
    ) -> IssuedAgentCredential:
        self._access.require(principal)
        await _require_memberships(self._groups, request.memberships)
        self._require_future_expiry(request.expires_at)
        agent_id = self._generator.generate_id().hex
        metadata = self._active_metadata(
            agent_id, request.display_name, request.memberships, request.expires_at, revision=1
        )
        record, token = self._build_credential(metadata)
        if not await self._store.insert(record):
            raise AgentCredentialConflict("Agent ID already exists")
        return IssuedAgentCredential(metadata=metadata, token=token)

    async def list_agents(
        self, principal: AdministratorPrincipal
    ) -> tuple[AgentCredentialMetadata, ...]:
        self._access.require(principal)
        credentials = await self._store.list_agents()
        now = _checked_now(self._clock)
        return tuple(_visible_status(metadata, now) for metadata in credentials)

    async def update(
        self, principal: AdministratorPrincipal, request: UpdateAgent
    ) -> AgentCredentialMetadata:
        self._access.require(principal)
        previous = await self._store.find(request.agent_id)
        if previous is None or previous.removed:
            raise AgentNotFound("Agent does not exist")
        if previous.metadata.revision != request.expected_revision:
            raise AgentCredentialConflict("Agent credential changed concurrently")
        metadata = previous.metadata.model_copy(update={
            "display_name": request.display_name,
            "memberships": request.memberships,
            "revision": request.expected_revision + 1,
        })
        await self._replace(previous, lambda: previous.model_copy(update={"metadata": metadata}))
        return _visible_status(metadata, _checked_now(self._clock))

    async def rotate(
        self, principal: AdministratorPrincipal, request: RotateAgentCredential
    ) -> IssuedAgentCredential:
        self._access.require(principal)
        previous = await self._store.find(request.agent_id)
        if previous is None or previous.removed:
            raise AgentNotFound("Agent does not exist")
        current = previous.metadata
        await _require_memberships(self._groups, current.memberships)
        self._require_future_expiry(request.expires_at)
        metadata = self._active_metadata(
            current.agent_id, current.display_name, current.memberships,
            request.expires_at, revision=current.revision + 1,
        )
        replacement, token = self._build_credential(metadata)
        if metadata.credential_id == current.credential_id or compare_digest(
            previous.digest, replacement.digest
        ):
            raise AgentCredentialConflict("Credential must differ from its predecessor")

        def replacement_if_unexpired() -> StoredAgentCredential:
            self._require_future_expiry(request.expires_at)
            return replacement

        await self._replace(previous, replacement_if_unexpired)
        return IssuedAgentCredential(metadata=metadata, token=token)

    async def revoke(self, principal: AdministratorPrincipal, agent_id: str) -> bool:
        self._access.require(principal)
        if _AGENT_ID_PATTERN.fullmatch(agent_id) is None:
            return False
        previous = await self._store.find(agent_id)
        if (
            previous is None
            or previous.removed
            or previous.metadata.status is AgentCredentialStatus.REVOKED
        ):
            return False

        metadata = previous.metadata.model_copy(update={
            "status": AgentCredentialStatus.REVOKED,
            "revision": previous.metadata.revision + 1,
        })
        await self._replace(previous, lambda: previous.model_copy(update={"metadata": metadata}))
        return True

    async def delete_revoked(
        self, principal: AdministratorPrincipal, request: DeleteAgentCredential
    ) -> None:
        self._access.require(principal)
        previous = await self._store.find(request.agent_id)
        if previous is None or previous.removed or previous.metadata.credential_id != request.credential_id:
            raise AgentNotFound("Agent credential not found")
        if previous.metadata.status is not AgentCredentialStatus.REVOKED:
            raise AgentCredentialConflict("Only revoked agent credentials can be deleted")
        metadata = previous.metadata.model_copy(update={"revision": previous.metadata.revision + 1})
        await self._replace(previous, lambda: previous.model_copy(update={
            "metadata": metadata, "removed": True,
        }))

    async def verify_for_public_mcp(self, token: SecretStr) -> PublicMcpAgentIdentity:
        return await self._verifier.verify_for_public_mcp(token)

    def _active_metadata(
        self,
        agent_id: str,
        display_name: str,
        memberships: tuple[GroupInstance, ...],
        expires_at: CredentialExpiry,
        revision: int,
    ) -> AgentCredentialMetadata:
        credential_id = self._generator.generate_id().hex
        if agent_id == credential_id:
            raise AgentCredentialConflict("Agent and credential IDs must differ")
        return AgentCredentialMetadata(
            agent_id=agent_id,
            display_name=display_name,
            memberships=memberships,
            revision=revision,
            credential_id=credential_id,
            expires_at=expires_at,
            status=AgentCredentialStatus.ACTIVE,
        )

    def _build_credential(
        self, metadata: AgentCredentialMetadata
    ) -> tuple[StoredAgentCredential, SecretStr]:
        secret = self._generator.generate_secret(_AGENT_SECRET_BYTES)
        if len(secret) != _AGENT_SECRET_BYTES:
            raise ValueError("Agent credential generator returned an invalid secret")
        encoded = urlsafe_b64encode(secret).decode("ascii").rstrip("=")
        bearer = f"{AGENT_BEARER_PREFIX}{metadata.agent_id}_{encoded}"
        return StoredAgentCredential(
            metadata=metadata,
            digest=_digest(bearer),
            removed=False,
        ), SecretStr(bearer)

    def _require_future_expiry(self, expires_at: CredentialExpiry) -> None:
        if is_expired(expires_at, _checked_now(self._clock)):
            raise InvalidAgentCredentialExpiry()

    async def _replace(
        self,
        previous: StoredAgentCredential,
        build_replacement: Callable[[], StoredAgentCredential],
    ) -> None:
        if not await self._store.compare_and_replace(previous, build_replacement):
            raise AgentCredentialConflict("Agent credential changed concurrently")
