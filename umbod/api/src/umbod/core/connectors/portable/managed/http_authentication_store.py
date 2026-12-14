import json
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
    accepts_authentication, accepts_credentials,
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
        headers = {target.target_id: target.token_headers for target in scope.targets}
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
                if row.connector_id in headers and self._describe(row, headers[row.connector_id].get(row.target_id, {})).available:
                    required.remove(target)
            ready.update(set(connectors) - {connector_id for connector_id, _ in required})
        return frozenset(ready)

    async def put(self, key: PortableHttpAuthenticationKey, authentication: PortableHttpAuthentication) -> None:
        async with self._locked_target(key) as (session, target, token_headers):
            await self.save_in_session(session, target, authentication, token_headers)

    async def save_in_session(
        self, session: DatabaseSession, target: ManagedHttpTargetKey, authentication: PortableHttpAuthentication, token_headers: dict[str, str],
    ) -> UUID:
        if not accepts_credentials(token_headers, authentication):
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.TYPE_MISMATCH)
        version = uuid4()
        encrypted_token = self._protect_token(target, str(version), authentication, token_headers)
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
        row = await self._credential_row(key, version, "bearer")
        credential = self._unprotect_token(row, {})
        if not isinstance(credential, BearerPortableHttp):
            raise PortableHttpAuthorizationUnavailable()
        return credential.bearer_token

    async def header_tokens_for(
        self, key: PortableHttpAuthenticationKey, version: UUID, token_headers: dict[str, str],
    ) -> dict[str, SecretStr]:
        if not token_headers:
            raise PortableHttpAuthorizationUnavailable()
        row = await self._credential_row(key, version, "header_token")
        credential = self._unprotect_token(row, token_headers)
        if not isinstance(credential, HeaderTokenPortableHttp):
            raise PortableHttpAuthorizationUnavailable()
        return credential.header_tokens

    async def _credential_row(
        self, key: PortableHttpAuthenticationKey, version: UUID, expected_type: str,
    ) -> ManagedHttpAuthenticationRow:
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
            if row is not None and row.version == str(version) and row.authentication_type == expected_type:
                return row
            raise PortableHttpAuthorizationUnavailable()
        raise failure from None

    def _describe(self, row: ManagedHttpAuthenticationRow, token_headers: dict[str, str]) -> VersionedPortableHttpAuthentication:
        authentication, version = _decode_metadata(row)
        available = accepts_authentication(token_headers, authentication.authentication_type)
        if authentication.authentication_type == "none":
            available = available and not row.encrypted_bearer_token
        elif available:
            try:
                self._unprotect_token(row, token_headers)
            except PortableHttpAuthorizationUnavailable:
                available = False
        return VersionedPortableHttpAuthentication(authentication, version, available)

    def _protect_token(
        self, target: ManagedHttpTargetKey, version: str, authentication: PortableHttpAuthentication, token_headers: dict[str, str],
    ) -> str:
        if isinstance(authentication, HeaderTokenPortableHttp):
            payload = json.dumps({slot: token.get_secret_value() for slot, token in authentication.header_tokens.items()})
        elif isinstance(authentication, BearerPortableHttp):
            payload = authentication.bearer_token.get_secret_value()
        else:
            return ""
        if not self._bearer_encryption_available:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.SECRET_UNAVAILABLE)
        scope = _secret_scope(target, authentication.origin, version, _purpose(token_headers))
        return self._cipher.encrypt(scope + payload)

    def _unprotect_token(
        self, row: ManagedHttpAuthenticationRow, token_headers: dict[str, str],
    ) -> BearerPortableHttp | HeaderTokenPortableHttp:
        if not self._bearer_encryption_available:
            raise PortableHttpAuthorizationUnavailable()
        try:
            plaintext = self._cipher.decrypt(row.encrypted_bearer_token)
            scope = _secret_scope(row, row.origin, row.version, _purpose(token_headers))
            if plaintext.startswith(scope):
                payload = plaintext.removeprefix(scope)
                if not token_headers:
                    return BearerPortableHttp(origin=row.origin, authentication_type="bearer", bearer_token=SecretStr(payload))
                tokens = json.loads(payload)
            else:
                tokens = _legacy_header_tokens(row, token_headers, plaintext)
            credential = HeaderTokenPortableHttp(origin=row.origin, authentication_type="header_token", header_tokens=tokens)
            if accepts_credentials(token_headers, credential):
                return credential
        except (ConnectorConfigurationDecryptionError, ValueError, RecursionError):
            pass
        raise PortableHttpAuthorizationUnavailable() from None

    @asynccontextmanager
    async def _locked_target(
        self, key: PortableHttpAuthenticationKey,
    ) -> AsyncIterator[tuple[DatabaseSession, ManagedHttpTargetKey, dict[str, str]]]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                scope = require_pinned_read(await find_pinned_http_targets(session, key.connector_id))
                revision_id = scope.pin.revision.revision_id
                if revision_id != key.expected_active_revision_id:
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.STALE)
                headers = {target.target_id: target.token_headers for target in scope.targets}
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


async def _token_headers(session: ReadSession, identifiers: set[str]) -> dict[str, dict[str, dict[str, str]]]:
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


def _legacy_header_tokens(
    row: ManagedHttpAuthenticationRow, token_headers: dict[str, str], plaintext: str,
) -> dict[str, SecretStr]:
    if token_headers.keys() != {"default"}:
        raise PortableHttpAuthorizationUnavailable()
    scope = _secret_scope(row, row.origin, row.version, f"portable-http-header:{token_headers['default']}")
    if not plaintext.startswith(scope):
        raise PortableHttpAuthorizationUnavailable()
    return {"default": SecretStr(plaintext.removeprefix(scope))}


def _purpose(token_headers: dict[str, str]) -> str:
    if not token_headers:
        return "portable-http-bearer"
    mapping = json.dumps(token_headers, sort_keys=True, separators=(",", ":"))
    return f"portable-http-header-set:v1:{mapping}"


def _secret_scope(target: ManagedHttpTargetKey, origin: str, version: str, purpose: str) -> str:
    return "\n".join((purpose, target.connector_id, target.revision_id, target.target_id, origin, version, ""))
