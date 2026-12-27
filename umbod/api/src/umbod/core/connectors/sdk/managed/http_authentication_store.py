import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from itertools import batched
from types import MappingProxyType
from uuid import UUID, uuid4

from pydantic import SecretStr

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError, ConnectorConfigurationSecretUnavailableError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, OneOf, PersistenceBusyError,
    PersistenceDecodingError, PersistenceOperationError, Query, ReadSession, Unordered,
)

from .catalog_models import ManagedInventoryAvailable
from .evidence import interpret_inventory
from .http_authentication import (
    BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp, SdkHttpAuthentication, SdkHttpAuthenticationError,
    SdkHttpAuthenticationErrorCode, SdkHttpAuthenticationKey, SdkHttpAuthenticationMetadata,
    SdkHttpAuthenticationSnapshot, SdkHttpAuthorizationUnavailable, UnauthenticatedSdkHttp,
    VersionedSdkHttpAuthentication,
    accepts_credentials, accepts_metadata, authentication_metadata,
)
from .http_binding_store import HTTP_BINDINGS, emit_provider_change
from .http_revision import HTTP_REVISION
from .http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from .pinned_source import (
    PinnedTargets, PinnedRead,
    find_pinned_targets, require_pinned_read,
)
from .ports import ManagedCatalogUnavailable
from .target_binding_store import BindingChange, RemoveBinding, binding_changes
from .target_readiness import bindings_ready
from .schema import (
    HTTP_AUTHENTICATION_CONNECTOR_ID,
    MANAGED_INVENTORY_CONNECTOR_ID, MANAGED_INVENTORY_TABLE,
    HTTP_TARGET_CONNECTOR_ID, MANAGED_HTTP_AUTHENTICATION_TABLE, MANAGED_HTTP_TARGET_TABLE,
    ManagedHttpAuthenticationRow, ManagedTargetKey,
)


class DatabaseSdkHttpAuthenticationStore:
    def __init__(self, database: Database, cipher: TextCipher, *, bearer_encryption_available: bool) -> None:
        self._database = database
        self._cipher = cipher
        self._bearer_encryption_available = bearer_encryption_available

    async def read(self, connector_id: UUID) -> SdkHttpAuthenticationSnapshot:
        try:
            async with self._database.read_session() as session:
                result = await self._find_snapshot(session, connector_id)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = ManagedCatalogUnavailable()
        else:
            return require_pinned_read(result)
        raise failure from None

    async def read_in_session(self, session: ReadSession, connector_id: UUID) -> SdkHttpAuthenticationSnapshot:
        return require_pinned_read(await self._find_snapshot(session, connector_id))

    async def _find_snapshot(
        self, session: ReadSession, connector_id: UUID,
    ) -> PinnedRead[SdkHttpAuthenticationSnapshot]:
        scope = await find_pinned_targets(session, connector_id)
        if not isinstance(scope, PinnedTargets):
            return scope
        return await self.read_for_scope(session, connector_id, scope)

    async def read_for_scope(
        self, session: ReadSession, connector_id: UUID, scope: PinnedTargets,
    ) -> SdkHttpAuthenticationSnapshot:
        rows = await HTTP_BINDINGS.credentials.for_revision(session, connector_id, scope.pin.revision.revision_id)
        targets = scope.targets.for_kind(HTTP_INVENTORY).declarations
        if {row.target_id for row in rows} - {target.target_id for target in targets}:
            raise ManagedCatalogUnavailable()
        return SdkHttpAuthenticationSnapshot(scope.pin, targets, self._configured(targets, rows))

    def _configured(
        self, targets: tuple[ManagedHttpTargetDeclaration, ...], rows: Sequence[ManagedHttpAuthenticationRow],
    ) -> Mapping[str, VersionedSdkHttpAuthentication]:
        declarations = {target.target_id: target for target in targets}
        return MappingProxyType({
            row.target_id: self._describe(row, declarations[row.target_id]) for row in rows if row.target_id in declarations
        })

    async def ready_connectors(
        self, session: ReadSession, revisions: Mapping[str, str],
    ) -> frozenset[str]:
        ready: set[str] = set()
        for connectors in batched(sorted(revisions), 100):
            descriptions: dict[str, dict[str, str]] = defaultdict(dict)
            targets = await session.find_many(
                MANAGED_HTTP_TARGET_TABLE, Query(OneOf(HTTP_TARGET_CONNECTOR_ID, connectors), AllFields(), Unordered()),
            )
            for target in targets:
                if target.revision_id == revisions[target.connector_id]:
                    descriptions[target.connector_id][target.target_id] = target.description
            inventories = await _inventories(session, connectors)
            credentials = await _credential_batches(session, revisions, connectors)
            for connector_id, inventory in inventories.items():
                try:
                    declared = inventory.restore(HTTP_INVENTORY, descriptions.get(connector_id, {})).declarations
                except ValueError:
                    continue
                rows = credentials.get(connector_id, ())
                if len(rows) == len(declared) and bindings_ready(declared, self._configured(declared, rows)):
                    ready.add(connector_id)
        return frozenset(ready)

    async def save_in_session(
        self, session: DatabaseSession, target: ManagedTargetKey, authentication: SdkHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> UUID:
        version = await self._install_binding(session, target, authentication, declaration)
        await emit_provider_change(session, UUID(target.connector_id), providers=((target.target_id, authentication.authentication_type),), revoked=())
        return version

    async def _install_binding(
        self, session: DatabaseSession, target: ManagedTargetKey, authentication: SdkHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> UUID:
        _validate_authentication(declaration, authentication)
        if target.target_id != declaration.target_id:
            raise SdkHttpAuthenticationError(SdkHttpAuthenticationErrorCode.TYPE_MISMATCH)
        version = uuid4()
        encrypted_token = self._protect_token(target, str(version), authentication, declaration.token_headers)
        row = ManagedHttpAuthenticationRow(
            connector_id=target.connector_id, revision_id=target.revision_id, target_id=target.target_id,
            origin=authentication.origin, authentication_type=authentication.authentication_type,
            encrypted_bearer_token=encrypted_token, version=str(version),
        )
        await HTTP_BINDINGS.save(session, target, row, version)
        return version

    async def replace_in_session(
        self, session: DatabaseSession, connector_id: UUID, previous: SdkHttpAuthenticationSnapshot,
        candidate_revision_id: UUID, targets: tuple[ManagedHttpTargetDeclaration, ...],
        replacements: Mapping[str, SdkHttpAuthentication],
    ) -> None:
        plan = HTTP_REVISION.plan(previous.targets, targets, previous.configured)
        if not plan.accepts(replacements):
            raise SdkHttpAuthorizationUnavailable()

        retained: dict[str, ManagedHttpAuthenticationRow] = {}
        retained_ids = plan.retained
        if retained_ids:
            rows = await HTTP_BINDINGS.credentials.for_revision(session, connector_id, previous.active_revision_id)
            retained = {row.target_id: row for row in rows if row.target_id in retained_ids}

        async def install(key: ManagedTargetKey, declaration: ManagedHttpTargetDeclaration) -> None:
            if key.target_id in replacements:
                await self._install_binding(session, key, replacements[key.target_id], declaration)
            elif key.target_id in retained and key.target_id in previous.configured:
                await self.retain_in_session(
                    session, key, retained[key.target_id], previous.configured[key.target_id], declaration,
                )
            else:
                raise SdkHttpAuthorizationUnavailable()

        await HTTP_BINDINGS.replace(session, connector_id, candidate_revision_id, targets, install)

    async def retain_in_session(
        self, session: DatabaseSession, target: ManagedTargetKey, row: ManagedHttpAuthenticationRow,
        expected: VersionedSdkHttpAuthentication, declaration: ManagedHttpTargetDeclaration,
    ) -> None:
        metadata = expected.authentication
        if (
            not expected.available or row.version != str(expected.version)
            or row.connector_id != target.connector_id or row.target_id != target.target_id
            or row.origin != metadata.origin or row.authentication_type != metadata.authentication_type
            or not accepts_metadata(declaration, metadata)
        ):
            raise SdkHttpAuthorizationUnavailable()
        authentication: SdkHttpAuthentication
        if metadata.authentication_type == "none":
            if row.encrypted_bearer_token:
                raise SdkHttpAuthorizationUnavailable()
            authentication = UnauthenticatedSdkHttp(origin=metadata.origin, authentication_type="none")
        else:
            authentication = self._unprotect_token(row, declaration.token_headers)
            if authentication_metadata(authentication) != metadata:
                raise SdkHttpAuthorizationUnavailable()
        await self._install_binding(session, target, authentication, declaration)

    def reviewed_changes(
        self, edits: Mapping[str, SdkHttpAuthentication | RemoveBinding], expected_versions: Mapping[str, UUID],
    ) -> BindingChange:
        if not self._bearer_encryption_available and any(
            edit is not RemoveBinding.REMOVE and edit.authentication_type != "none" for edit in edits.values()
        ):
            raise SdkHttpAuthenticationError(SdkHttpAuthenticationErrorCode.SECRET_UNAVAILABLE)
        return binding_changes(
            HTTP_INVENTORY, edits, self.save_in_session, remove_http_in_session,
            lambda: SdkHttpAuthenticationError(SdkHttpAuthenticationErrorCode.TARGET_UNDECLARED),
            expected_versions, _binding_versions, HTTP_BINDINGS.revision_generations, _validate_authentication,
        )

    async def bearer_token_for(self, key: SdkHttpAuthenticationKey, version: UUID) -> SecretStr:
        row = await self._credential_row(key, version, "bearer")
        credential = self._unprotect_token(row, {})
        if not isinstance(credential, BearerSdkHttp):
            raise SdkHttpAuthorizationUnavailable()
        return credential.bearer_token

    async def oauth2_for(self, key: SdkHttpAuthenticationKey, version: UUID) -> OAuth2SdkHttp:
        try:
            async with self._database.read_session() as session:
                scope = await find_pinned_targets(session, key.connector_id)
                if not isinstance(scope, PinnedTargets) or scope.pin.revision.revision_id != key.expected_active_revision_id:
                    raise SdkHttpAuthorizationUnavailable()
                row = await _read_credential(session, key, version, "oauth2")
                credential = self._unprotect_token(row, {})
                if not isinstance(credential, OAuth2SdkHttp) or not any(
                    target.target_id == key.target_id and accepts_credentials(target, credential)
                    for target in scope.targets.for_kind(HTTP_INVENTORY).declarations
                ):
                    raise SdkHttpAuthorizationUnavailable()
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SdkHttpAuthorizationUnavailable()
        else:
            return credential
        raise failure from None

    async def header_tokens_for(
        self, key: SdkHttpAuthenticationKey, version: UUID, token_headers: dict[str, str],
    ) -> dict[str, SecretStr]:
        if not token_headers:
            raise SdkHttpAuthorizationUnavailable()
        row = await self._credential_row(key, version, "header_token")
        credential = self._unprotect_token(row, token_headers)
        if not isinstance(credential, HeaderTokenSdkHttp):
            raise SdkHttpAuthorizationUnavailable()
        return credential.header_tokens

    async def _credential_row(
        self, key: SdkHttpAuthenticationKey, version: UUID, expected_type: str,
    ) -> ManagedHttpAuthenticationRow:
        try:
            async with self._database.read_session() as session:
                return await _read_credential(session, key, version, expected_type)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SdkHttpAuthorizationUnavailable()
        raise failure from None

    def _describe(self, row: ManagedHttpAuthenticationRow, declaration: ManagedHttpTargetDeclaration) -> VersionedSdkHttpAuthentication:
        metadata, version = decode_http_metadata(row)
        if metadata.authentication_type == "none":
            available = not row.encrypted_bearer_token and accepts_metadata(declaration, metadata)
        else:
            try:
                credential = self._unprotect_token(row, declaration.token_headers)
            except SdkHttpAuthorizationUnavailable:
                available = False
            else:
                metadata = authentication_metadata(credential)
                available = accepts_credentials(declaration, credential)
        return VersionedSdkHttpAuthentication(metadata, version, available)

    def _protect_token(
        self, target: ManagedTargetKey, version: str, authentication: SdkHttpAuthentication, token_headers: dict[str, str],
    ) -> str:
        if isinstance(authentication, HeaderTokenSdkHttp):
            payload = json.dumps({slot: token.get_secret_value() for slot, token in authentication.header_tokens.items()})
        elif isinstance(authentication, OAuth2SdkHttp):
            payload = json.dumps({
                **authentication_metadata(authentication).model_dump(),
                "client_id": authentication.client_id,
                "client_secret": authentication.client_secret.get_secret_value(),
            })
        elif isinstance(authentication, BearerSdkHttp):
            payload = authentication.bearer_token.get_secret_value()
        else:
            return ""
        if not self._bearer_encryption_available:
            raise SdkHttpAuthenticationError(SdkHttpAuthenticationErrorCode.SECRET_UNAVAILABLE)
        scope = _secret_scope(target, authentication.origin, version, _purpose(authentication.authentication_type, token_headers))
        return self._cipher.encrypt(scope + payload)

    def _unprotect_token(
        self, row: ManagedHttpAuthenticationRow, token_headers: dict[str, str],
    ) -> BearerSdkHttp | HeaderTokenSdkHttp | OAuth2SdkHttp:
        if not self._bearer_encryption_available:
            raise SdkHttpAuthorizationUnavailable()
        try:
            plaintext = self._cipher.decrypt(row.encrypted_bearer_token)
            scope = _secret_scope(row, row.origin, row.version, _purpose(row.authentication_type, token_headers))
            if not plaintext.startswith(scope):
                raise SdkHttpAuthorizationUnavailable()
            payload = plaintext.removeprefix(scope)
            if row.authentication_type == "oauth2":
                oauth = OAuth2SdkHttp.model_validate_json(payload)
                if oauth.origin != row.origin:
                    raise SdkHttpAuthorizationUnavailable()
                return oauth
            if row.authentication_type == "bearer":
                return BearerSdkHttp(origin=row.origin, authentication_type="bearer", bearer_token=SecretStr(payload))
            tokens = json.loads(payload)
            credential = HeaderTokenSdkHttp(origin=row.origin, authentication_type="header_token", header_tokens=tokens)
            if credential.header_tokens.keys() == token_headers.keys():
                return credential
        except (ConnectorConfigurationDecryptionError, ConnectorConfigurationSecretUnavailableError, ValueError, RecursionError):
            pass
        raise SdkHttpAuthorizationUnavailable() from None


async def remove_http_in_session(session: DatabaseSession, key: ManagedTargetKey) -> None:
    await HTTP_BINDINGS.remove(session, key)
    await emit_provider_change(session, UUID(key.connector_id), providers=(), revoked=(key.target_id,))


def _validate_authentication(declaration: ManagedHttpTargetDeclaration, authentication: SdkHttpAuthentication) -> None:
    if not accepts_credentials(declaration, authentication):
        raise SdkHttpAuthenticationError(SdkHttpAuthenticationErrorCode.TYPE_MISMATCH)


async def _binding_versions(session: ReadSession, connector_id: UUID, revision_id: UUID) -> dict[str, UUID]:
    rows = await HTTP_BINDINGS.credentials.for_revision(session, connector_id, revision_id)
    return {row.target_id: decode_http_metadata(row)[1] for row in rows}


async def _read_credential(
    session: ReadSession, key: SdkHttpAuthenticationKey, version: UUID, expected_type: str,
) -> ManagedHttpAuthenticationRow:
    target = ManagedTargetKey.for_revision(key.connector_id, key.expected_active_revision_id, key.target_id)
    row = await HTTP_BINDINGS.credentials.find(session, target)
    if row is None or row.version != str(version) or row.authentication_type != expected_type:
        raise SdkHttpAuthorizationUnavailable()
    return row


async def _credential_batches(
    session: ReadSession, revisions: Mapping[str, str], connectors: tuple[str, ...],
) -> dict[str, list[ManagedHttpAuthenticationRow]]:
    if not connectors:
        return {}
    rows = await session.find_many(
        MANAGED_HTTP_AUTHENTICATION_TABLE,
        Query(OneOf(HTTP_AUTHENTICATION_CONNECTOR_ID, connectors), AllFields(), Unordered()),
    )
    credentials: dict[str, list[ManagedHttpAuthenticationRow]] = defaultdict(list)
    for row in rows:
        if row.revision_id == revisions[row.connector_id]:
            credentials[row.connector_id].append(row)
    return credentials


async def _inventories(session: ReadSession, identifiers: tuple[str, ...]) -> dict[str, ManagedInventoryAvailable]:
    rows = await session.find_many(
        MANAGED_INVENTORY_TABLE,
        Query(OneOf(MANAGED_INVENTORY_CONNECTOR_ID, identifiers), AllFields(), Unordered()),
    )
    return {
        row.connector_id: inventory for row in rows
        if isinstance(inventory := interpret_inventory(row.tool_keys), ManagedInventoryAvailable)
    }


def decode_http_metadata(row: ManagedHttpAuthenticationRow) -> tuple[SdkHttpAuthenticationMetadata, UUID]:
    try:
        version = UUID(row.version)
        if str(version) != row.version:
            raise ValueError()
        return SdkHttpAuthenticationMetadata(origin=row.origin, authentication_type=row.authentication_type), version
    except ValueError:
        failure = PersistenceDecodingError(MANAGED_HTTP_AUTHENTICATION_TABLE.name, "metadata", ValueError("Invalid stored authentication metadata"))
    raise failure from None


def _purpose(authentication_type: str, token_headers: dict[str, str]) -> str:
    if authentication_type == "oauth2":
        return "portable-http-oauth2:v1"
    if authentication_type == "bearer":
        return "portable-http-bearer"
    if authentication_type != "header_token" or not token_headers:
        raise SdkHttpAuthorizationUnavailable()
    mapping = json.dumps(token_headers, sort_keys=True, separators=(",", ":"))
    return f"portable-http-header-set:v1:{mapping}"


def _secret_scope(target: ManagedTargetKey, origin: str, version: str, purpose: str) -> str:
    return "\n".join((purpose, target.connector_id, target.revision_id, target.target_id, origin, version, ""))
