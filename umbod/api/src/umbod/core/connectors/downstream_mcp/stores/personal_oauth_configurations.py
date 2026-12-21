import json
from .personal_oauth_application_schema import PERSONAL_OAUTH_APPLICATION_TABLE, PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID
from datetime import UTC, datetime

from umbod.core.publishing.events import connector_publication_changed_event
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_TABLE, PublicationStateKey, PublicationStateRecord
from .personal_oauth_setup_schema import PERSONAL_OAUTH_SETUP_TABLE, PERSONAL_OAUTH_SETUP_CONNECTOR_ID

from .personal_discovery_schema import PERSONAL_DISCOVERY_TABLE, PERSONAL_DISCOVERY_CONNECTOR_ID
from uuid import uuid4

from pydantic import MISSING, SecretStr, ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalConnection, Unauthorized
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfiguration, PersonalOAuthConfigurationConflict,
    PersonalOAuthConfigurationQuery, PersonalOAuthConfigurationUnavailable,
    PersonalOAuthPolicy, PersonalOAuthSettings,
    ReplacePersonalOAuthConfiguration, legacy_personal_oauth_policy,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthConfigurationResponse
from umbod.core.connectors.downstream_mcp.stores.personal_oauth_configuration_schema import (
    PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID, PERSONAL_OAUTH_CONFIGURATION_TABLE,
    PersonalOAuthConfigurationKey, PersonalOAuthConfigurationRecord,
)
from umbod.core.connectors.downstream_mcp.stores.personal_oauth_schema import PERSONAL_OAUTH_ATTEMPT_CONNECTOR_ID, PERSONAL_OAUTH_ATTEMPT_TABLE
from umbod.core.connectors.downstream_mcp.stores.ports import CONNECTOR_DEFINITION_ADAPTER
from umbod.core.connectors.downstream_mcp.stores.schema import (
    CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE,
    PERSONAL_CONNECTION_CONNECTOR_ID, PERSONAL_CONNECTION_TABLE,
    PersonalConnectionRecord, PersonalConnectionRecordKey,
)
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import AllFields, Database, DatabaseSession, DeleteQuery, Equals, Query, ReadSession, TransactionMode, Unordered, UpsertCommand


def _serialize_secret(value: object) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    raise TypeError("Unsupported OAuth configuration value")


async def load_personal_oauth_configuration(
    session: ReadSession, cipher: TextCipher, connector_id: str
) -> PersonalOAuthConfiguration:
    _, configuration = await load_personal_oauth_connector(session, cipher, connector_id)
    return configuration


async def load_personal_oauth_connector(
    session: ReadSession, cipher: TextCipher, connector_id: str
) -> tuple[OAuthConnectorDefinition, PersonalOAuthConfiguration]:
    definition = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        Query(filter=Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, connector_id), projection=AllFields(), ordering=Unordered()),
    )
    if definition is None:
        raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable")
    try:
        validated_definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(definition.document)
    except ValidationError:
        raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable") from None
    if not isinstance(validated_definition, OAuthConnectorDefinition) or validated_definition.connector_id != connector_id or not validated_definition.is_personal:
        raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable")
    row = await session.find_one(
        PERSONAL_OAUTH_CONFIGURATION_TABLE,
        Query(filter=Equals(PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID, connector_id), projection=AllFields(), ordering=Unordered()),
    )
    if row is None:
        return validated_definition, PersonalOAuthConfiguration(connector_id=connector_id, policy=legacy_personal_oauth_policy())
    try:
        configuration = PersonalOAuthConfiguration.model_validate_json(cipher.decrypt(row.document))
    except (ConnectorConfigurationDecryptionError, ValidationError):
        raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable") from None
    if configuration.connector_id != connector_id or configuration.policy.revision != row.revision or row.connector_id != connector_id:
        raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable") from None
    return validated_definition, configuration


def _require_revision(configuration: PersonalOAuthConfiguration, expected_revision: str) -> None:
    if configuration.policy.revision != expected_revision:
        raise PersonalOAuthConfigurationConflict("Personal OAuth configuration revision conflict")


async def personal_review_policy_in_session(
    session: DatabaseSession, cipher: TextCipher, connector_id: str, *, expected_policy_revision: str, assign_identity: bool,
) -> tuple[str, PersonalOAuthConfigurationResponse]:
    _, configuration = await load_personal_oauth_connector(session, cipher, connector_id)
    _require_revision(configuration, expected_policy_revision)
    if assign_identity and not configuration.installation_id:
        configuration = configuration.model_copy(update={"installation_id": str(uuid4())})
        await _upsert_configuration(session, cipher, configuration)
    return configuration.installation_id, PersonalOAuthConfigurationResponse.project(connector_id, configuration.policy)


async def install_personal_oauth_configuration(
    session: DatabaseSession, cipher: TextCipher, connector_id: str, settings: PersonalOAuthSettings
) -> PersonalOAuthConfiguration:
    return await _save_configuration(session, cipher, connector_id, settings, installation_id=str(uuid4()))


async def _save_configuration(
    session: DatabaseSession, cipher: TextCipher, connector_id: str, settings: PersonalOAuthSettings, *, installation_id: str
) -> PersonalOAuthConfiguration:
    await session.delete(PERSONAL_OAUTH_APPLICATION_TABLE, DeleteQuery(Equals(PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID, connector_id)))
    configuration = PersonalOAuthConfiguration(
        connector_id=connector_id,
        installation_id=installation_id,
        policy=PersonalOAuthPolicy(revision=uuid4().hex, requested_scopes=settings.requested_scopes, client=settings.client),
    )
    await _upsert_configuration(session, cipher, configuration)
    return configuration


async def _upsert_configuration(
    session: DatabaseSession, cipher: TextCipher, configuration: PersonalOAuthConfiguration,
) -> None:
    connector_id = configuration.connector_id
    await session.upsert(
        PERSONAL_OAUTH_CONFIGURATION_TABLE,
        UpsertCommand(
            key=PersonalOAuthConfigurationKey(connector_id=connector_id),
            row=PersonalOAuthConfigurationRecord(
                connector_id=connector_id, revision=configuration.policy.revision,
                document=cipher.encrypt(json.dumps(configuration.model_dump(mode="python"), default=_serialize_secret)),
            ),
        ),
    )


async def _invalidate_connections(session: DatabaseSession, cipher: TextCipher, connector_id: str, rotate_unauthorized: bool) -> int:
    await session.delete(PERSONAL_DISCOVERY_TABLE, DeleteQuery(Equals(PERSONAL_DISCOVERY_CONNECTOR_ID, connector_id)))
    rows = await session.find_many(
        PERSONAL_CONNECTION_TABLE,
        Query(filter=Equals(PERSONAL_CONNECTION_CONNECTOR_ID, connector_id), projection=AllFields(), ordering=Unordered()),
    )
    invalidated = 0
    for row in rows:
        try:
            current = PersonalConnection.model_validate_json(cipher.decrypt(row.document))
        except (ConnectorConfigurationDecryptionError, ValidationError):
            raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable") from None
        if (current.key.principal.namespace, current.key.principal.subject, current.key.connector_id) != (row.namespace, row.subject, connector_id):
            raise PersonalOAuthConfigurationUnavailable("Personal OAuth configuration unavailable") from None
        if isinstance(current.authorization, Unauthorized) and not rotate_unauthorized:
            continue
        invalidated += 1
        replacement = PersonalConnection(key=current.key, enabled=current.enabled, authorization=Unauthorized(), revision=uuid4().hex)
        await session.upsert(
            PERSONAL_CONNECTION_TABLE,
            UpsertCommand(
                key=PersonalConnectionRecordKey(namespace=row.namespace, subject=row.subject, connector_id=connector_id),
                row=PersonalConnectionRecord(namespace=row.namespace, subject=row.subject, connector_id=connector_id, document=cipher.encrypt(replacement.model_dump_json())),
            ),
        )
    return invalidated


async def _invalidate_setup(session: DatabaseSession, connector_id: str) -> None:
    await session.delete(PERSONAL_OAUTH_SETUP_TABLE, DeleteQuery(Equals(PERSONAL_OAUTH_SETUP_CONNECTOR_ID, connector_id)))
    publication = await session.find_one(PUBLICATION_STATE_TABLE, Query(filter=Equals(PUBLICATION_STATE_CONNECTOR_ID, connector_id), projection=AllFields(), ordering=Unordered()))
    if publication is not None and publication.published:
        await session.upsert(PUBLICATION_STATE_TABLE, UpsertCommand(key=PublicationStateKey(connector_id=connector_id), row=PublicationStateRecord(connector_id=connector_id, published=False, previously_published=True, revision=publication.revision + 1, updated_at=datetime.now(UTC).isoformat())))
        await append_event_in_session(session, connector_publication_changed_event(connector_id, "unpublished"))


class EncryptedPersonalOAuthConfigurationStore:
    def __init__(self, database: Database, cipher: TextCipher) -> None:
        self._database = database
        self._cipher = cipher

    async def delete_connector(self, connector_id: str) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            removed = await session.delete(
                PERSONAL_OAUTH_CONFIGURATION_TABLE,
                DeleteQuery(Equals(PERSONAL_OAUTH_CONFIGURATION_CONNECTOR_ID, connector_id)),
            )
            await session.delete(PERSONAL_OAUTH_APPLICATION_TABLE, DeleteQuery(Equals(PERSONAL_OAUTH_APPLICATION_CONNECTOR_ID, connector_id)))
            await _invalidate_setup(session, connector_id)
            invalidated = await _invalidate_connections(session, self._cipher, connector_id, rotate_unauthorized=bool(removed))
            if removed or invalidated:
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", connector_id))

    async def get(self, query: PersonalOAuthConfigurationQuery) -> PersonalOAuthConfiguration:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            return await load_personal_oauth_configuration(session, self._cipher, query.connector_id)

    async def replace(self, command: ReplacePersonalOAuthConfiguration) -> PersonalOAuthConfiguration:
        from umbod.core.connectors.downstream_mcp import setup

        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            current = await load_personal_oauth_configuration(session, self._cipher, command.connector_id)
            _require_revision(current, command.expected_revision)
            if command.review is MISSING:
                return await self._replace_policy(session, current, command.settings)
            return await setup.replace_personal_in_session(
                session, command.review, current, lambda: self._replace_policy(session, current, command.settings),
            )

    async def _replace_policy(
        self, session: DatabaseSession, current: PersonalOAuthConfiguration, settings: PersonalOAuthSettings,
    ) -> PersonalOAuthConfiguration:
        if settings.client.kind not in ("preconfigured_confidential", "dynamic_confidential") and (
            settings.requested_scopes == current.policy.requested_scopes and settings.client == current.policy.client
        ):
            return current
        connector_id = current.connector_id
        await _invalidate_setup(session, connector_id)
        await session.delete(PERSONAL_OAUTH_ATTEMPT_TABLE, DeleteQuery(Equals(PERSONAL_OAUTH_ATTEMPT_CONNECTOR_ID, connector_id)))
        await _invalidate_connections(session, self._cipher, connector_id, rotate_unauthorized=True)
        configuration = await _save_configuration(
            session, self._cipher, connector_id, settings, installation_id=current.installation_id or str(uuid4()),
        )
        await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", connector_id))
        return configuration
