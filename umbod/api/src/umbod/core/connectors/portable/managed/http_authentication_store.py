import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from itertools import batched
from types import MappingProxyType
from uuid import UUID, uuid4

from pydantic import SecretStr, ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import (
    AllFields, AllOf, Database, DatabaseSession, DeleteQuery, Equals, OneOf, PersistenceBusyError,
    PersistenceDecodingError, PersistenceOperationError, Query, ReadSession, TransactionMode, Unordered, UpsertCommand,
)

from .catalog_models import ManagedToolInventoryAvailable
from .evidence import interpret_tool_inventory
from .http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, PortableHttpAuthentication, PortableHttpAuthenticationError,
    PortableHttpAuthenticationErrorCode, PortableHttpAuthenticationKey, PortableHttpAuthenticationMetadata,
    PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable, UnauthenticatedPortableHttp,
    VersionedPortableHttpAuthentication,
    accepts_credentials, accepts_metadata, authentication_metadata,
)
from .models import ManagedHttpTargetDeclaration
from .pinned_source import (
    PinnedPortableHttpTargets, PinnedPortableSourceUnavailable, PinnedRead,
    find_pinned_http_targets, require_pinned_read,
)
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .readiness_store import emit_provider_change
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
        return await self.read_for_scope(session, connector_id, scope)

    async def read_for_scope(
        self, session: ReadSession, connector_id: UUID, scope: PinnedPortableHttpTargets,
    ) -> PortableHttpAuthenticationSnapshot:
        rows = await authentication_rows(session, connector_id, scope.pin.revision.revision_id)
        declarations = {target.target_id: target for target in scope.targets}
        configured = {row.target_id: self._describe(row, declarations[row.target_id]) for row in rows if row.target_id in declarations}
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
                (row.connector_id, row.target_id): row.description for row in targets if row.revision_id == revisions[row.connector_id]
            }
            inventories = await _inventories(session, connectors)
            incomplete = {
                connector_id for connector_id, inventory in inventories.items()
                if any((connector_id, target_id) not in required for target_id in inventory.http_requirements.keys() | inventory.token_headers.keys())
            }
            requiring_authentication = {connector_id for connector_id, _ in required}
            configured = await session.find_many(
                MANAGED_HTTP_AUTHENTICATION_TABLE,
                Query(OneOf(HTTP_AUTHENTICATION_CONNECTOR_ID, tuple(sorted(requiring_authentication))), AllFields(), Unordered()),
            ) if requiring_authentication else ()
            for row in configured:
                target = (row.connector_id, row.target_id)
                if target not in required or row.revision_id != revisions[row.connector_id] or row.connector_id not in inventories:
                    continue
                try:
                    declaration = inventories[row.connector_id].http_target(row.target_id, required[target])
                except ValidationError:
                    continue
                if self._describe(row, declaration).available:
                    del required[target]
            ready.update(inventories.keys() - incomplete - {connector_id for connector_id, _ in required})
        return frozenset(ready)

    async def put(self, key: PortableHttpAuthenticationKey, authentication: PortableHttpAuthentication) -> None:
        async with self._locked_target(key) as (session, target, declaration):
            await self.save_in_session(session, target, authentication, declaration)

    async def save_in_session(
        self, session: DatabaseSession, target: ManagedHttpTargetKey, authentication: PortableHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> UUID:
        version = await self.install_binding(session, target, authentication, declaration)
        await emit_provider_change(session, UUID(target.connector_id), providers=((target.target_id, authentication.authentication_type),), revoked=())
        return version

    async def install_binding(
        self, session: DatabaseSession, target: ManagedHttpTargetKey, authentication: PortableHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> UUID:
        if target.target_id != declaration.target_id or not accepts_credentials(declaration, authentication):
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.TYPE_MISMATCH)
        version = uuid4()
        encrypted_token = self._protect_token(target, str(version), authentication, declaration.token_headers)
        row = ManagedHttpAuthenticationRow(
            connector_id=target.connector_id, revision_id=target.revision_id, target_id=target.target_id,
            origin=authentication.origin, authentication_type=authentication.authentication_type,
            encrypted_bearer_token=encrypted_token, version=str(version),
        )
        await session.upsert(MANAGED_HTTP_AUTHENTICATION_TABLE, UpsertCommand(key=target, row=row))
        await _record_generation(session, target, version)
        return version

    async def retain_in_session(
        self, session: DatabaseSession, target: ManagedHttpTargetKey, row: ManagedHttpAuthenticationRow,
        expected: VersionedPortableHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> None:
        metadata = expected.authentication
        if (
            not expected.available or row.version != str(expected.version)
            or row.connector_id != target.connector_id or row.target_id != target.target_id
            or row.origin != metadata.origin or row.authentication_type != metadata.authentication_type
            or not accepts_metadata(declaration, metadata)
        ):
            raise PortableHttpAuthorizationUnavailable()
        authentication: PortableHttpAuthentication
        if metadata.authentication_type == "none":
            if row.encrypted_bearer_token:
                raise PortableHttpAuthorizationUnavailable()
            authentication = UnauthenticatedPortableHttp(origin=metadata.origin, authentication_type="none")
        else:
            authentication = self._unprotect_token(row, declaration.token_headers)
            if authentication_metadata(authentication) != metadata:
                raise PortableHttpAuthorizationUnavailable()
        await self.install_binding(session, target, authentication, declaration)

    async def delete(self, key: PortableHttpAuthenticationKey) -> None:
        async with self._locked_target(key) as (session, target, _):
            await session.delete(MANAGED_HTTP_AUTHENTICATION_TABLE, DeleteQuery(_target_filter(target)))
            await _record_generation(session, target, uuid4())
            await emit_provider_change(session, key.connector_id, providers=(), revoked=(key.target_id,))

    async def bearer_token_for(self, key: PortableHttpAuthenticationKey, version: UUID) -> SecretStr:
        row = await self._credential_row(key, version, "bearer")
        credential = self._unprotect_token(row, {})
        if not isinstance(credential, BearerPortableHttp):
            raise PortableHttpAuthorizationUnavailable()
        return credential.bearer_token

    async def oauth2_for(self, key: PortableHttpAuthenticationKey, version: UUID) -> OAuth2PortableHttp:
        try:
            async with self._database.read_session() as session:
                scope = await find_pinned_http_targets(session, key.connector_id)
                if not isinstance(scope, PinnedPortableHttpTargets) or scope.pin.revision.revision_id != key.expected_active_revision_id:
                    raise PortableHttpAuthorizationUnavailable()
                row = await _read_credential(session, key, version, "oauth2")
                credential = self._unprotect_token(row, {})
                if not isinstance(credential, OAuth2PortableHttp) or not any(
                    target.target_id == key.target_id and accepts_credentials(target, credential) for target in scope.targets
                ):
                    raise PortableHttpAuthorizationUnavailable()
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = PortableHttpAuthorizationUnavailable()
        else:
            return credential
        raise failure from None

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
        try:
            async with self._database.read_session() as session:
                return await _read_credential(session, key, version, expected_type)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = PortableHttpAuthorizationUnavailable()
        raise failure from None

    def _describe(self, row: ManagedHttpAuthenticationRow, declaration: ManagedHttpTargetDeclaration) -> VersionedPortableHttpAuthentication:
        metadata, version = _decode_metadata(row)
        if metadata.authentication_type == "none":
            available = not row.encrypted_bearer_token and accepts_metadata(declaration, metadata)
        else:
            try:
                credential = self._unprotect_token(row, declaration.token_headers)
            except PortableHttpAuthorizationUnavailable:
                available = False
            else:
                metadata = authentication_metadata(credential)
                available = accepts_credentials(declaration, credential)
        return VersionedPortableHttpAuthentication(metadata, version, available)

    def _protect_token(
        self, target: ManagedHttpTargetKey, version: str, authentication: PortableHttpAuthentication, token_headers: dict[str, str],
    ) -> str:
        if isinstance(authentication, HeaderTokenPortableHttp):
            payload = json.dumps({slot: token.get_secret_value() for slot, token in authentication.header_tokens.items()})
        elif isinstance(authentication, OAuth2PortableHttp):
            payload = json.dumps({
                **authentication_metadata(authentication).model_dump(),
                "client_id": authentication.client_id,
                "client_secret": authentication.client_secret.get_secret_value(),
            })
        elif isinstance(authentication, BearerPortableHttp):
            payload = authentication.bearer_token.get_secret_value()
        else:
            return ""
        if not self._bearer_encryption_available:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.SECRET_UNAVAILABLE)
        scope = _secret_scope(target, authentication.origin, version, _purpose(authentication.authentication_type, token_headers))
        return self._cipher.encrypt(scope + payload)

    def _unprotect_token(
        self, row: ManagedHttpAuthenticationRow, token_headers: dict[str, str],
    ) -> BearerPortableHttp | HeaderTokenPortableHttp | OAuth2PortableHttp:
        if not self._bearer_encryption_available:
            raise PortableHttpAuthorizationUnavailable()
        try:
            plaintext = self._cipher.decrypt(row.encrypted_bearer_token)
            scope = _secret_scope(row, row.origin, row.version, _purpose(row.authentication_type, token_headers))
            if plaintext.startswith(scope):
                payload = plaintext.removeprefix(scope)
                if row.authentication_type == "oauth2":
                    oauth = OAuth2PortableHttp.model_validate_json(payload)
                    if oauth.origin != row.origin:
                        raise PortableHttpAuthorizationUnavailable()
                    return oauth
                if row.authentication_type == "bearer":
                    return BearerPortableHttp(origin=row.origin, authentication_type="bearer", bearer_token=SecretStr(payload))
                tokens = json.loads(payload)
            else:
                tokens = _legacy_header_tokens(row, token_headers, plaintext)
            credential = HeaderTokenPortableHttp(origin=row.origin, authentication_type="header_token", header_tokens=tokens)
            if credential.header_tokens.keys() == token_headers.keys():
                return credential
        except (ConnectorConfigurationDecryptionError, ValueError, RecursionError):
            pass
        raise PortableHttpAuthorizationUnavailable() from None

    @asynccontextmanager
    async def _locked_target(
        self, key: PortableHttpAuthenticationKey,
    ) -> AsyncIterator[tuple[DatabaseSession, ManagedHttpTargetKey, ManagedHttpTargetDeclaration]]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                scope = require_pinned_read(await find_pinned_http_targets(session, key.connector_id))
                revision_id = scope.pin.revision.revision_id
                if revision_id != key.expected_active_revision_id:
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.STALE)
                declarations = {target.target_id: target for target in scope.targets}
                if key.target_id not in declarations:
                    raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.TARGET_UNDECLARED)
                target = ManagedHttpTargetKey(
                    connector_id=str(key.connector_id), revision_id=str(revision_id), target_id=key.target_id,
                )
                yield session, target, declarations[key.target_id]
        except (ManagedConnectorNotFound, PortableHttpAuthenticationError):
            raise
        except PinnedPortableSourceUnavailable:
            raise ManagedCatalogUnavailable() from None
        except Exception:
            raise PortableHttpAuthenticationError(PortableHttpAuthenticationErrorCode.WRITE_UNCONFIRMED) from None


async def _read_credential(
    session: ReadSession, key: PortableHttpAuthenticationKey, version: UUID, expected_type: str,
) -> ManagedHttpAuthenticationRow:
    target = ManagedHttpTargetKey(
        connector_id=str(key.connector_id), revision_id=str(key.expected_active_revision_id), target_id=key.target_id,
    )
    row = await session.find_one(MANAGED_HTTP_AUTHENTICATION_TABLE, Query(_target_filter(target), AllFields(), Unordered()))
    if row is None or row.version != str(version) or row.authentication_type != expected_type:
        raise PortableHttpAuthorizationUnavailable()
    return row


async def authentication_rows(
    session: ReadSession, connector_id: UUID, revision_id: UUID,
) -> Sequence[ManagedHttpAuthenticationRow]:
    return await session.find_many(
        MANAGED_HTTP_AUTHENTICATION_TABLE,
        Query(AllOf((
            Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, str(connector_id)),
            Equals(HTTP_AUTHENTICATION_REVISION_ID, str(revision_id)),
        )), AllFields(), Unordered()),
    )


async def _inventories(session: ReadSession, identifiers: tuple[str, ...]) -> dict[str, ManagedToolInventoryAvailable]:
    rows = await session.find_many(
        MANAGED_TOOL_CATALOG_TABLE,
        Query(OneOf(MANAGED_TOOL_CATALOG_CONNECTOR_ID, identifiers), AllFields(), Unordered()),
    )
    return {
        row.connector_id: inventory for row in rows
        if isinstance(inventory := interpret_tool_inventory(row.tool_keys), ManagedToolInventoryAvailable)
    }


async def _record_generation(session: DatabaseSession, target: ManagedHttpTargetKey, version: UUID) -> None:
    row = HttpBindingGeneration(**target.model_dump(), generation=str(version))
    await session.upsert(HTTP_BINDING_GENERATIONS, UpsertCommand(key=target, row=row))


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
    if row.authentication_type != "header_token" or token_headers.keys() != {"default"}:
        raise PortableHttpAuthorizationUnavailable()
    scope = _secret_scope(row, row.origin, row.version, f"portable-http-header:{token_headers['default']}")
    if not plaintext.startswith(scope):
        raise PortableHttpAuthorizationUnavailable()
    return {"default": SecretStr(plaintext.removeprefix(scope))}


def _purpose(authentication_type: str, token_headers: dict[str, str]) -> str:
    if authentication_type == "oauth2":
        return "portable-http-oauth2:v1"
    if authentication_type == "bearer":
        return "portable-http-bearer"
    if authentication_type != "header_token" or not token_headers:
        raise PortableHttpAuthorizationUnavailable()
    mapping = json.dumps(token_headers, sort_keys=True, separators=(",", ":"))
    return f"portable-http-header-set:v1:{mapping}"


def _secret_scope(target: ManagedHttpTargetKey, origin: str, version: str, purpose: str) -> str:
    return "\n".join((purpose, target.connector_id, target.revision_id, target.target_id, origin, version, ""))
