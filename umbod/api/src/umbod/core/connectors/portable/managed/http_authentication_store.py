from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from itertools import batched
from types import MappingProxyType
from uuid import UUID, uuid4

from pydantic import SecretStr

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.identity.portable import portable_permission_id
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Equals, OneOf, PersistenceBusyError,
    PersistenceDecodingError, PersistenceOperationError, Query, ReadSession, TransactionMode, Unordered, UpsertCommand,
)

from .catalog_models import ManagedToolInventoryAvailable
from .evidence import interpret_tool_inventory
from .http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, PortableHttpAuthentication, PortableHttpAuthenticationError,
    PortableHttpAuthenticationErrorCode, PortableHttpAuthenticationKey, PortableHttpAuthenticationMetadata,
    PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable, VersionedPortableHttpAuthentication,
    accepts_authentication, validate_bearer_token, validate_header_token,
)
from .pinned_source import (
    PinnedPortableHttpTargets, PinnedPortableSourceUnavailable, PinnedRead,
    find_pinned_http_targets, require_pinned_read,
)
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    HTTP_AUTHENTICATION_CONNECTOR_ID, HTTP_AUTHENTICATION_REVISION_ID, HTTP_AUTHENTICATION_TARGET_ID,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID, MANAGED_TOOL_CATALOG_TABLE,
    HTTP_TARGET_CONNECTOR_ID, MANAGED_HTTP_AUTHENTICATION_TABLE, MANAGED_HTTP_TARGET_TABLE,
    HTTP_BINDING_GENERATIONS, HttpBindingGeneration, ManagedHttpAuthenticationRow, ManagedHttpTargetKey,
)


class DatabasePortableHttpAuthenticationStore:
    def __init__(self, database: Database, cipher: TextCipher, *, bearer_encryption_available: bool) -> None:
        self._database = database
        self._cipher = cipher
        self._bearer_encryption_available = bearer_encryption_available

    async def read(self, connector_id: UUID) -> PortableHttpAuthenticationSnapshot:
        try:
            async with self._database.read_session() as session:
                result = await self._find_snapshot(session, connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = ManagedCatalogUnavailable()
        else:
            return require_pinned_read(result)
        raise failure from None

    async def read_in_session(self, session: ReadSession, connector_id: UUID) -> PortableHttpAuthenticationSnapshot:
        return require_pinned_read(await self._find_snapshot(session, connector_id))

    async def _find_snapshot(
        self, session: ReadSession, connector_id: UUID,
    ) -> PinnedRead[PortableHttpAuthenticationSnapshot]:
        scope = await find_pinned_http_targets(session, connector_id)
        if not isinstance(scope, PinnedPortableHttpTargets):
            return scope
        rows = await session.find_many(
            MANAGED_HTTP_AUTHENTICATION_TABLE,
            Query(AllOf((
                Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, str(connector_id)),
                Equals(HTTP_AUTHENTICATION_REVISION_ID, str(scope.pin.revision.revision_id)),
            )), AllFields(), Unordered()),
        )
        headers = {target.target_id: target.token_header for target in scope.targets}
        configured = {row.target_id: self._describe(row, headers[row.target_id]) for row in rows if row.target_id in headers}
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
            headers = await _token_headers(session, requiring_authentication)
            configured = await session.find_many(
                MANAGED_HTTP_AUTHENTICATION_TABLE,
                Query(OneOf(HTTP_AUTHENTICATION_CONNECTOR_ID, tuple(sorted(requiring_authentication))), AllFields(), Unordered()),
            ) if requiring_authentication else ()
            for row in configured:
                target = (row.connector_id, row.target_id)
                if target not in required or row.revision_id != revisions[row.connector_id]:
                    continue
                if row.connector_id in headers and self._describe(row, headers[row.connector_id].get(row.target_id, "")).available:
                    required.remove(target)
            ready.update(set(connectors) - {connector_id for connector_id, _ in required})
        return frozenset(ready)

    async def put(self, key: PortableHttpAuthenticationKey, authentication: PortableHttpAuthentication) -> None:
        async with self._locked_target(key) as (session, target, token_header):
            await self.save_in_session(session, target, authentication, token_header)

    async def save_in_session(
        self, session: DatabaseSession, target: ManagedHttpTargetKey, authentication: PortableHttpAuthentication, token_header: str,
    ) -> UUID:
        if not accepts_authentication(token_header, authentication.authentication_type):
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.TYPE_MISMATCH)
        version = uuid4()
        encrypted_token = self._protect_token(target, str(version), authentication, token_header)
        row = ManagedHttpAuthenticationRow(
            connector_id=target.connector_id, revision_id=target.revision_id, target_id=target.target_id,
            origin=authentication.origin, authentication_type=authentication.authentication_type,
            encrypted_bearer_token=encrypted_token, version=str(version),
        )
        await session.upsert(MANAGED_HTTP_AUTHENTICATION_TABLE, UpsertCommand(key=target, row=row))
        await _record_change(session, target, version)
        return version

    async def delete(self, key: PortableHttpAuthenticationKey) -> None:
        async with self._locked_target(key) as (session, target, _):
            await session.delete(MANAGED_HTTP_AUTHENTICATION_TABLE, DeleteQuery(_target_filter(target)))
            await _record_change(session, target, uuid4())

    async def bearer_token_for(self, key: PortableHttpAuthenticationKey, version: UUID) -> SecretStr:
        return await self._token_for(key, version, "")

    async def header_token_for(self, key: PortableHttpAuthenticationKey, version: UUID, header_name: str) -> SecretStr:
        if not header_name:
            raise PortableHttpAuthorizationUnavailable()
        return await self._token_for(key, version, header_name)

    async def _token_for(self, key: PortableHttpAuthenticationKey, version: UUID, token_header: str) -> SecretStr:
        target = ManagedHttpTargetKey(
            connector_id=str(key.connector_id), revision_id=str(key.expected_active_revision_id), target_id=key.target_id,
        )
        try:
            async with self._database.read_session() as session:
                row = await session.find_one(
                    MANAGED_HTTP_AUTHENTICATION_TABLE, Query(_target_filter(target), AllFields(), Unordered()),
                )
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = PortableHttpAuthorizationUnavailable()
        else:
            expected_type = "header_token" if token_header else "bearer"
            if row is not None and row.version == str(version) and row.authentication_type == expected_type:
                return self._unprotect_token(row, token_header)
            raise PortableHttpAuthorizationUnavailable()
        raise failure from None

    def _describe(self, row: ManagedHttpAuthenticationRow, token_header: str) -> VersionedPortableHttpAuthentication:
        authentication, version = _decode_metadata(row)
        available = accepts_authentication(token_header, authentication.authentication_type)
        if authentication.authentication_type == "none":
            available = available and not row.encrypted_bearer_token
        elif available:
            try:
                self._unprotect_token(row, token_header)
            except PortableHttpAuthorizationUnavailable:
                available = False
        return VersionedPortableHttpAuthentication(authentication, version, available)

    def _protect_token(
        self, target: ManagedHttpTargetKey, version: str, authentication: PortableHttpAuthentication, token_header: str,
    ) -> str:
        if isinstance(authentication, HeaderTokenPortableHttp):
            token = authentication.header_token
        elif isinstance(authentication, BearerPortableHttp):
            token = authentication.bearer_token
        else:
            return ""
        if not self._bearer_encryption_available:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.SECRET_UNAVAILABLE)
        scope = _secret_scope(target, authentication.origin, version, token_header)
        return self._cipher.encrypt(scope + token.get_secret_value())

    def _unprotect_token(self, row: ManagedHttpAuthenticationRow, token_header: str) -> SecretStr:
        if not self._bearer_encryption_available:
            raise PortableHttpAuthorizationUnavailable()
        try:
            plaintext = self._cipher.decrypt(row.encrypted_bearer_token)
            scope = _secret_scope(row, row.origin, row.version, token_header)
            if not plaintext.startswith(scope):
                raise PortableHttpAuthorizationUnavailable()
            token = SecretStr(plaintext.removeprefix(scope))
            return validate_header_token(token) if token_header else validate_bearer_token(token)
        except (ConnectorConfigurationDecryptionError, ValueError):
            failure = PortableHttpAuthorizationUnavailable()
        raise failure from None

    @asynccontextmanager
    async def _locked_target(
        self, key: PortableHttpAuthenticationKey,
    ) -> AsyncIterator[tuple[DatabaseSession, ManagedHttpTargetKey, str]]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                scope = require_pinned_read(await find_pinned_http_targets(session, key.connector_id))
                revision_id = scope.pin.revision.revision_id
                if revision_id != key.expected_active_revision_id:
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.STALE)
                headers = {target.target_id: target.token_header for target in scope.targets}
                if key.target_id not in headers:
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.TARGET_UNDECLARED)
                target = ManagedHttpTargetKey(
                    connector_id=str(key.connector_id), revision_id=str(revision_id), target_id=key.target_id,
                )
                yield session, target, headers[key.target_id]
        except (ManagedConnectorNotFound, PortableHttpAuthenticationError):
            raise
        except PinnedPortableSourceUnavailable:
            raise ManagedCatalogUnavailable() from None
        except Exception:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.WRITE_UNCONFIRMED) from None


async def _token_headers(session: ReadSession, identifiers: set[str]) -> dict[str, dict[str, str]]:
    if not identifiers:
        return {}
    rows = await session.find_many(
        MANAGED_TOOL_CATALOG_TABLE,
        Query(OneOf(MANAGED_TOOL_CATALOG_CONNECTOR_ID, tuple(sorted(identifiers))), AllFields(), Unordered()),
    )
    return {
        row.connector_id: inventory.token_headers for row in rows
        if isinstance(inventory := interpret_tool_inventory(row.tool_keys), ManagedToolInventoryAvailable)
    }


async def _record_change(session: DatabaseSession, target: ManagedHttpTargetKey, version: UUID) -> None:
    row = HttpBindingGeneration(**target.model_dump(), generation=str(version))
    await session.upsert(HTTP_BINDING_GENERATIONS, UpsertCommand(key=target, row=row))
    await append_event_in_session(
        session, connector_discovery_changed_event("portable", portable_permission_id(UUID(target.connector_id))),
    )


def _decode_metadata(row: ManagedHttpAuthenticationRow) -> tuple[PortableHttpAuthenticationMetadata, UUID]:
    try:
        return PortableHttpAuthenticationMetadata(origin=row.origin, authentication_type=row.authentication_type), UUID(row.version)
    except ValueError:
        failure = PersistenceDecodingError(MANAGED_HTTP_AUTHENTICATION_TABLE.name, "metadata", ValueError("Invalid stored authentication metadata"))
    raise failure from None


def _target_filter(target: ManagedHttpTargetKey) -> AllOf[ManagedHttpAuthenticationRow]:
    return AllOf((
        Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, target.connector_id),
        Equals(HTTP_AUTHENTICATION_REVISION_ID, target.revision_id),
        Equals(HTTP_AUTHENTICATION_TARGET_ID, target.target_id),
    ))


def _secret_scope(target: ManagedHttpTargetKey, origin: str, version: str, token_header: str) -> str:
    purpose = f"portable-http-header:{token_header}" if token_header else "portable-http-bearer"
    return "\n".join((purpose, target.connector_id, target.revision_id, target.target_id, origin, version, ""))
