from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from itertools import batched
from types import MappingProxyType
from uuid import UUID, uuid4

from pydantic import SecretStr

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.identity.portable import portable_permission_id
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Equals, OneOf, Query, ReadSession,
    TransactionMode, Unordered, UpsertCommand,
)

from .http_authentication import (
    BearerPortableHttp, PortableHttpAuthentication, PortableHttpAuthenticationError,
    PortableHttpAuthenticationErrorCode, PortableHttpAuthenticationKey, PortableHttpAuthenticationMetadata,
    PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable, VersionedPortableHttpAuthentication,
    validate_bearer_token,
)
from .pinned_source import (
    PinnedPortableHttpTargets, PinnedPortableSourceUnavailable, _read_http_targets,
    read_effective_pin_metadata, read_managed_connector,
)
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    HTTP_AUTHENTICATION_CONNECTOR_ID, HTTP_AUTHENTICATION_REVISION_ID, HTTP_AUTHENTICATION_TARGET_ID,
    HTTP_TARGET_CONNECTOR_ID, MANAGED_HTTP_AUTHENTICATION_TABLE, MANAGED_HTTP_TARGET_TABLE,
    ManagedHttpAuthenticationRow, ManagedHttpTargetKey,
)


class DatabasePortableHttpAuthenticationStore:
    def __init__(self, database: Database, configuration_secret: str) -> None:
        self._database = database
        self._configuration_secret_available = bool(configuration_secret.strip())
        self._cipher = AuthenticatedTextCipher(configuration_secret)

    async def read(self, connector_id: UUID) -> PortableHttpAuthenticationSnapshot:
        try:
            async with self._database.read_session() as session:
                return await self.read_in_session(session, connector_id)
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_in_session(self, session: ReadSession, connector_id: UUID) -> PortableHttpAuthenticationSnapshot:
        scope = await _authentication_scope(session, connector_id)
        rows = await session.find_many(
            MANAGED_HTTP_AUTHENTICATION_TABLE,
            Query(AllOf((
                Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, str(connector_id)),
                Equals(HTTP_AUTHENTICATION_REVISION_ID, str(scope.pin.revision.revision_id)),
            )), AllFields(), Unordered()),
        )
        target_ids = {target.target_id for target in scope.targets}
        configured = {row.target_id: self._describe(row) for row in rows if row.target_id in target_ids}
        return PortableHttpAuthenticationSnapshot(scope.pin, scope.targets, MappingProxyType(configured))

    async def configured_connectors(
        self, session: ReadSession, revisions: Mapping[str, str],
    ) -> frozenset[str]:
        ready: set[str] = set()
        for connectors in batched(sorted(revisions), 100):
            targets = await session.find_many(
                MANAGED_HTTP_TARGET_TABLE, Query(OneOf(HTTP_TARGET_CONNECTOR_ID, connectors), AllFields(), Unordered()),
            )
            required = {
                (row.connector_id, row.target_id) for row in targets if row.revision_id == revisions[row.connector_id]
            }
            requiring_authentication = {connector_id for connector_id, _ in required}
            configured = await session.find_many(
                MANAGED_HTTP_AUTHENTICATION_TABLE,
                Query(OneOf(HTTP_AUTHENTICATION_CONNECTOR_ID, tuple(sorted(requiring_authentication))), AllFields(), Unordered()),
            ) if requiring_authentication else ()
            for row in configured:
                target = (row.connector_id, row.target_id)
                if target in required and row.revision_id == revisions[row.connector_id] and self._describe(row).available:
                    required.remove(target)
            ready.update(set(connectors) - {connector_id for connector_id, _ in required})
        return frozenset(ready)

    async def put(self, key: PortableHttpAuthenticationKey, authentication: PortableHttpAuthentication) -> None:
        async with self._locked_target(key) as (session, target):
            version = str(uuid4())
            encrypted_token = self._protect_token(target, version, authentication)
            row = ManagedHttpAuthenticationRow(
                connector_id=target.connector_id, revision_id=target.revision_id, target_id=target.target_id,
                origin=authentication.origin, authentication_type=authentication.authentication_type,
                encrypted_bearer_token=encrypted_token, version=version,
            )
            await session.upsert(MANAGED_HTTP_AUTHENTICATION_TABLE, UpsertCommand(key=target, row=row))

    async def delete(self, key: PortableHttpAuthenticationKey) -> None:
        async with self._locked_target(key) as (session, target):
            await session.delete(MANAGED_HTTP_AUTHENTICATION_TABLE, DeleteQuery(_target_filter(target)))

    async def bearer_token_for(self, key: PortableHttpAuthenticationKey, version: UUID) -> SecretStr:
        target = ManagedHttpTargetKey(
            connector_id=str(key.connector_id), revision_id=str(key.expected_active_revision_id), target_id=key.target_id,
        )
        try:
            async with self._database.read_session() as session:
                row = await session.find_one(
                    MANAGED_HTTP_AUTHENTICATION_TABLE, Query(_target_filter(target), AllFields(), Unordered()),
                )
            if row is not None and row.version == str(version) and row.authentication_type == "bearer":
                return self._unprotect_token(row)
        except Exception:
            raise PortableHttpAuthorizationUnavailable() from None
        raise PortableHttpAuthorizationUnavailable()

    def _describe(self, row: ManagedHttpAuthenticationRow) -> VersionedPortableHttpAuthentication:
        authentication = PortableHttpAuthenticationMetadata(origin=row.origin, authentication_type=row.authentication_type)
        available = not row.encrypted_bearer_token
        if authentication.authentication_type == "bearer":
            try:
                self._unprotect_token(row)
                available = True
            except PortableHttpAuthorizationUnavailable:
                available = False
        return VersionedPortableHttpAuthentication(authentication, UUID(row.version), available)

    def _protect_token(
        self, target: ManagedHttpTargetKey, version: str, authentication: PortableHttpAuthentication,
    ) -> str:
        if not isinstance(authentication, BearerPortableHttp):
            return ""
        if not self._configuration_secret_available:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.SECRET_UNAVAILABLE)
        scope = _secret_scope(target, authentication.origin, version)
        return self._cipher.encrypt(scope + authentication.bearer_token.get_secret_value())

    def _unprotect_token(self, row: ManagedHttpAuthenticationRow) -> SecretStr:
        if not self._configuration_secret_available:
            raise PortableHttpAuthorizationUnavailable()
        try:
            plaintext = self._cipher.decrypt(row.encrypted_bearer_token)
            scope = _secret_scope(row, row.origin, row.version)
            if plaintext.startswith(scope):
                return validate_bearer_token(SecretStr(plaintext.removeprefix(scope)))
        except (ConnectorConfigurationDecryptionError, ValueError):
            raise PortableHttpAuthorizationUnavailable() from None
        raise PortableHttpAuthorizationUnavailable()

    @asynccontextmanager
    async def _locked_target(
        self, key: PortableHttpAuthenticationKey,
    ) -> AsyncIterator[tuple[DatabaseSession, ManagedHttpTargetKey]]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                scope = await _authentication_scope(session, key.connector_id)
                revision_id = scope.pin.revision.revision_id
                if revision_id != key.expected_active_revision_id:
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.STALE)
                if not any(target.target_id == key.target_id for target in scope.targets):
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.TARGET_UNDECLARED)
                target = ManagedHttpTargetKey(
                    connector_id=str(key.connector_id), revision_id=str(revision_id), target_id=key.target_id,
                )
                yield session, target
                await append_event_in_session(
                    session, connector_discovery_changed_event("portable", portable_permission_id(key.connector_id)),
                )
        except (ManagedConnectorNotFound, PortableHttpAuthenticationError):
            raise
        except PinnedPortableSourceUnavailable:
            raise ManagedCatalogUnavailable() from None
        except Exception:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.WRITE_UNCONFIRMED) from None


def _target_filter(target: ManagedHttpTargetKey) -> AllOf[ManagedHttpAuthenticationRow]:
    return AllOf((
        Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, target.connector_id),
        Equals(HTTP_AUTHENTICATION_REVISION_ID, target.revision_id),
        Equals(HTTP_AUTHENTICATION_TARGET_ID, target.target_id),
    ))


def _secret_scope(target: ManagedHttpTargetKey, origin: str, version: str) -> str:
    return "\n".join(("portable-http-bearer", target.connector_id, target.revision_id, target.target_id, origin, version, ""))


async def _authentication_scope(session: ReadSession, connector_id: UUID) -> PinnedPortableHttpTargets:
    managed = await read_managed_connector(session, connector_id)
    pin = await read_effective_pin_metadata(session, managed)
    return PinnedPortableHttpTargets(pin, await _read_http_targets(session, connector_id, pin))
