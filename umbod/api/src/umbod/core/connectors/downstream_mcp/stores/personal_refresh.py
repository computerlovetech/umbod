from .personal_discovery_projection import update_personal_discovery
from .personal_oauth_applications import require_grant_application

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from pydantic import ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import AllOf, Database, DatabaseSession, Equals, OneOf, PersistenceDecodingError, TransactionMode, UpsertCommand
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE, CONNECTOR_PERMISSION_CONNECTOR_ID, CONNECTOR_PERMISSION_GROUP_ID
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE, PUBLICATION_STATE_CONNECTOR_ID

from ..models import uses_personal_oauth
from ..personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from ..personal.oauth.grants import (
    ExpiringPersonalToken,
    PersonalOAuthGrant,
    PresentPersonalRefreshToken,
    validated_bound_grant,
)
from ..personal.connections import Authorized, PersonalConnection, PersonalConnectionKey
from ..personal.oauth.refresh import (
    CompletePersonalRefresh,
    FailPersonalRefresh,
    PersonalRefreshChanged,
    PersonalRefreshClaim,
    PersonalRefreshClientUnsupported,
    PersonalRefreshCommand,
    PersonalRefreshConflict,
    PersonalRefreshReconnectRequired,
    PersonalRefreshSuccessor,
    PersonalRefreshTemporary,
    PersonalRefreshUnavailable,
    PersonalRefreshUnsupported,
    ReservePersonalRenewal,
    ReservePersonalRefresh,
)
from .personal_authorization_rejection_records import authorization_fingerprint, clear_rejection, matching_rejection
from .personal_connection_records import load_personal_connection
from .personal_oauth_configurations import load_personal_oauth_configuration
from .personal_oauth_schema import PERSONAL_OAUTH_ATTEMPT_TABLE, PERSONAL_OAUTH_ATTEMPT_NAMESPACE, PERSONAL_OAUTH_ATTEMPT_SUBJECT, PERSONAL_OAUTH_ATTEMPT_CONNECTOR_ID
from .personal_refresh_records import UnsupportedRefreshClient, clear_refresh, load_refresh, load_refresh_record, save_refresh
from .ports import CONNECTOR_DEFINITION_ADAPTER
from .queries import query_all
from .schema import CONNECTOR_DEFINITION_TABLE, CONNECTOR_DEFINITION_CONNECTOR_ID, PERSONAL_CONNECTION_TABLE, PersonalConnectionRecord, PersonalConnectionRecordKey


class EncryptedPersonalRefreshStore:
    def __init__(self, database: Database, cipher: TextCipher, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._cipher = cipher
        self._clock = clock

    async def _capture(self, session: DatabaseSession, key: PersonalConnectionKey, groups: tuple[str, ...], now: datetime, claim_id: str, deadline: datetime) -> PersonalRefreshClaim:
        connection = await load_personal_connection(session, self._cipher, key)
        if not isinstance(connection, PersonalConnection) or not connection.enabled or not isinstance(connection.authorization, Authorized):
            raise PersonalRefreshUnsupported()
        row = await session.find_one(CONNECTOR_DEFINITION_TABLE, query_all(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, key.connector_id)))
        if row is None:
            raise PersonalRefreshChanged()
        definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(row.document)
        if definition.connector_id != key.connector_id or not uses_personal_oauth(definition):
            raise PersonalRefreshUnsupported()
        configuration = await load_personal_oauth_configuration(session, self._cipher, key.connector_id)
        try:
            grant = validated_bound_grant(connection.authorization, key, now, definition, configuration.policy)
            await require_grant_application(session, self._cipher, grant, now)
        except ValueError:
            raise PersonalRefreshUnsupported() from None
        publication = await session.find_one(PUBLICATION_STATE_TABLE, query_all(Equals(PUBLICATION_STATE_CONNECTOR_ID, key.connector_id)))
        permission = await session.find_one(CONNECTOR_PERMISSION_TABLE, query_all(AllOf((Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, key.connector_id), OneOf(CONNECTOR_PERMISSION_GROUP_ID, groups))))) if groups else None
        if publication is None or not publication.published or permission is None:
            raise PersonalRefreshChanged()
        if await matching_rejection(session, self._cipher, connection):
            raise PersonalRefreshReconnectRequired()
        fingerprint = hashlib.sha256(json.dumps(definition.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return PersonalRefreshClaim(key=key, claim_id=claim_id, group_ids=groups, expected_revision=connection.revision, credential_fingerprint=authorization_fingerprint(connection.authorization), definition_fingerprint=fingerprint, policy=configuration.policy, grant=grant, deadline=deadline, status="preparing")

    async def reserve(self, command: ReservePersonalRefresh) -> PersonalRefreshClaim:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self._reserve(session, command)

    async def reserve_renewal(self, command: ReservePersonalRenewal) -> PersonalRefreshClaim | PersonalRefreshSuccessor:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            result = await self._current(session, command)
            if isinstance(result, PersonalRefreshSuccessor):
                return result
            return await self._reserve(session, command)

    async def _current(self, session: DatabaseSession, command: ReservePersonalRenewal) -> PersonalConnection | PersonalRefreshSuccessor:
        connection = await load_personal_connection(session, self._cipher, command.key)
        if not isinstance(connection, PersonalConnection) or not connection.enabled:
            raise PersonalRefreshChanged()
        if connection.revision == command.expected_revision:
            return connection
        record = await load_refresh_record(session, self._cipher, command.key)
        if not isinstance(record, PersonalRefreshSuccessor) or record.previous_revision != command.expected_revision or record.revision != connection.revision:
            raise PersonalRefreshChanged()
        now = self._clock()
        await self._capture(session, command.key, command.group_ids, now, command.claim_id, now + timedelta(seconds=30))
        return record

    async def successor(self, command: ReservePersonalRenewal) -> PersonalRefreshSuccessor:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            result = await self._current(session, command)
            if isinstance(result, PersonalRefreshSuccessor):
                return result
            record = await load_refresh_record(session, self._cipher, command.key)
            if isinstance(record, PersonalRefreshClaim):
                if record.expected_revision != command.expected_revision:
                    raise PersonalRefreshChanged()
                self._check_claim(record, self._clock(), automatic=True)
            if isinstance(record, UnsupportedRefreshClient) and record.revision == command.expected_revision:
                raise PersonalRefreshClientUnsupported()
            raise PersonalRefreshTemporary()

    @staticmethod
    def _check_claim(claim: PersonalRefreshClaim, now: datetime, *, automatic: bool) -> None:
        if claim.status == "preparing" and claim.deadline <= now:
            return
        if claim.status == "refresh_denied":
            raise PersonalRefreshReconnectRequired()
        if claim.status == "refresh_uncertain" or claim.deadline <= now:
            if automatic:
                raise PersonalRefreshUnavailable()
            raise PersonalRefreshReconnectRequired()
        raise PersonalRefreshConflict()

    async def _reserve(self, session: DatabaseSession, command: ReservePersonalRefresh) -> PersonalRefreshClaim:
        now = max(command.now, self._clock())
        claim = await self._capture(session, command.key, command.group_ids, now, command.claim_id, now + timedelta(seconds=30))
        if claim.grant.client_mode == "dynamic_public" or not isinstance(claim.grant.refresh_token, PresentPersonalRefreshToken):
            raise PersonalRefreshUnsupported()
        existing = await load_refresh_record(session, self._cipher, command.key)
        if isinstance(existing, UnsupportedRefreshClient) and existing.revision == claim.expected_revision:
            raise PersonalRefreshClientUnsupported()
        if isinstance(existing, PersonalRefreshClaim) and existing.credential_fingerprint == claim.credential_fingerprint:
            self._check_claim(existing, now, automatic=isinstance(command, ReservePersonalRenewal))
        from .personal_oauth_attempts import EncryptedPersonalOAuthAttemptStore, TerminalAttempt

        attempts = EncryptedPersonalOAuthAttemptStore(self._database, self._cipher, self._clock)
        rows = await session.find_many(PERSONAL_OAUTH_ATTEMPT_TABLE, query_all(AllOf((Equals(PERSONAL_OAUTH_ATTEMPT_NAMESPACE, command.key.principal.namespace), Equals(PERSONAL_OAUTH_ATTEMPT_SUBJECT, command.key.principal.subject), Equals(PERSONAL_OAUTH_ATTEMPT_CONNECTOR_ID, command.key.connector_id)))))
        for row in rows:
            attempt = attempts._decode(row)
            if not isinstance(attempt, TerminalAttempt) and attempt.expires_at > now:
                raise PersonalRefreshConflict()
        await save_refresh(session, self._cipher, claim)
        await update_personal_discovery(session, self._cipher, claim.key)
        await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", claim.key.connector_id))
        return claim

    async def _owned(self, session: DatabaseSession, command: PersonalRefreshCommand) -> PersonalRefreshClaim:
        claim = await load_refresh(session, self._cipher, command.key)
        if claim is None or claim.claim_id != command.claim_id:
            raise PersonalRefreshChanged()
        return claim

    async def _revalidate(self, session: DatabaseSession, claim: PersonalRefreshClaim, now: datetime) -> None:
        if now >= claim.deadline:
            raise PersonalRefreshChanged()
        current = await self._capture(session, claim.key, claim.group_ids, now, claim.claim_id, claim.deadline)
        if current != claim.model_copy(update={"status": "preparing"}):
            raise PersonalRefreshChanged()

    async def exchange(self, command: PersonalRefreshCommand) -> PersonalRefreshClaim:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            claim = await self._owned(session, command)
            if claim.status != "preparing":
                raise PersonalRefreshConflict()
            await self._revalidate(session, claim, max(command.now, self._clock()))
            claim = claim.model_copy(update={"status": "exchanging"})
            await save_refresh(session, self._cipher, claim)
            await update_personal_discovery(session, self._cipher, claim.key)
            await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", claim.key.connector_id))
            return claim

    async def release(self, command: PersonalRefreshCommand) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            claim = await load_refresh(session, self._cipher, command.key)
            if claim is not None and claim.claim_id == command.claim_id and claim.status == "preparing":
                await clear_refresh(session, command.key)
                await update_personal_discovery(session, self._cipher, command.key)
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", command.key.connector_id))

    async def fail(self, command: FailPersonalRefresh) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            claim = await load_refresh(session, self._cipher, command.key)
            if claim is None or claim.claim_id != command.claim_id or claim.status != "exchanging":
                return
            connection = await load_personal_connection(session, self._cipher, command.key)
            if isinstance(connection, PersonalConnection) and isinstance(connection.authorization, Authorized) and authorization_fingerprint(connection.authorization) == claim.credential_fingerprint:
                if command.reason == "client_unsupported":
                    await save_refresh(session, self._cipher, UnsupportedRefreshClient(key=claim.key, revision=claim.expected_revision))
                elif command.reason == "not_sent":
                    await clear_refresh(session, command.key)
                else:
                    await save_refresh(session, self._cipher, claim.model_copy(update={"status": command.reason}))
                await update_personal_discovery(session, self._cipher, command.key)
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", command.key.connector_id))

    async def complete(self, command: CompletePersonalRefresh) -> str:
        changed = False
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            claim = await self._owned(session, command)
            if claim.status != "exchanging":
                raise PersonalRefreshChanged()
            now = max(command.now, self._clock())
            try:
                await self._revalidate(session, claim, now)
                grant = PersonalOAuthGrant.model_validate_json(command.authorization.authorization.get_secret_value())
                old_binding = claim.grant.model_dump(exclude={"access_token", "refresh_token", "issued_at", "lifetime", "granted_scopes"})
                new_binding = grant.model_dump(exclude={"access_token", "refresh_token", "issued_at", "lifetime", "granted_scopes"})
                if old_binding != new_binding or not set(grant.granted_scopes).issubset(claim.grant.granted_scopes) or (isinstance(grant.lifetime, ExpiringPersonalToken) and grant.lifetime.expires_at <= now) or grant.issued_at > now:
                    raise PersonalRefreshChanged()
            except (
                PersonalRefreshChanged,
                PersonalRefreshReconnectRequired,
                PersonalRefreshUnsupported,
                PersonalOAuthConfigurationUnavailable,
                ConnectorConfigurationDecryptionError,
                PersistenceDecodingError,
                ValidationError,
            ):
                connection = await load_personal_connection(session, self._cipher, command.key)
                if isinstance(connection, PersonalConnection) and isinstance(connection.authorization, Authorized) and authorization_fingerprint(connection.authorization) == claim.credential_fingerprint:
                    await save_refresh(session, self._cipher, claim.model_copy(update={"status": "refresh_uncertain"}))
                    await update_personal_discovery(session, self._cipher, command.key)
                    await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", command.key.connector_id))
                changed = True
            else:
                connection = await load_personal_connection(session, self._cipher, command.key)
                replacement = connection.model_copy(update={"authorization": command.authorization, "revision": uuid4().hex})
                payload = replacement.model_dump(mode="json")
                payload["authorization"]["authorization"] = command.authorization.authorization.get_secret_value()
                key = PersonalConnectionRecordKey(namespace=claim.key.principal.namespace, subject=claim.key.principal.subject, connector_id=claim.key.connector_id)
                await session.upsert(PERSONAL_CONNECTION_TABLE, UpsertCommand(key=key, row=PersonalConnectionRecord(**key.model_dump(), document=self._cipher.encrypt(json.dumps(payload)))))
                await save_refresh(session, self._cipher, PersonalRefreshSuccessor(
                    key=claim.key, previous_revision=claim.expected_revision, revision=replacement.revision,
                ))
                await clear_rejection(session, command.key)
                await update_personal_discovery(session, self._cipher, command.key)
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", command.key.connector_id))
        if changed:
            raise PersonalRefreshChanged()
        return replacement.revision
