from datetime import UTC, datetime
from uuid import uuid4

from umbod.core.configuration.events import connector_configuration_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session

from umbod.core.configuration.models import EncryptedConnectorConfiguration
from umbod.core.configuration.persistence.stores.schema import (
    CONFIGURATION_GENERATIONS,
    ConfigurationGeneration,
    CONNECTOR_CONFIGURATION_CONNECTOR_ID,
    ENCRYPTED_CONNECTOR_CONFIGURATION_PROJECTION,
    ConnectorConfigurationKey,
    ConnectorConfigurationRecord,
)
from umbod.core.persistence import (
    TransactionMode,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Query,
    Table,
    Unordered,
    UpsertCommand,
)


class EncryptedConnectorConfigurationStoreService:
    def __init__(
        self,
        database: Database,
        connector_configurations: Table[ConnectorConfigurationRecord, ConnectorConfigurationKey],
    ) -> None:
        self._database = database
        self._connector_configurations = connector_configurations

    async def save_encrypted_configuration(
        self, configuration: EncryptedConnectorConfiguration
    ) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await save_configuration_in_session(session, self._connector_configurations, configuration)

    async def get_encrypted_configuration(
        self, connector_id: str
    ) -> EncryptedConnectorConfiguration | None:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            result = await session.find_one(
                self._connector_configurations,
                Query(
                    filter=Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, connector_id),
                    projection=ENCRYPTED_CONNECTOR_CONFIGURATION_PROJECTION,
                    ordering=Unordered(),
                ),
            )
        if result is None:
            return None
        return EncryptedConnectorConfiguration(
            connector_id=result.connector_id,
            ciphertext=result.ciphertext,
        )

    async def delete_encrypted_configuration(self, connector_id: str) -> None:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(
                self._connector_configurations,
                DeleteQuery(Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, connector_id)),
            )
            await _changed(session, connector_id)


async def save_configuration_in_session(
    session: DatabaseSession,
    table: Table[ConnectorConfigurationRecord, ConnectorConfigurationKey],
    configuration: EncryptedConnectorConfiguration,
) -> str:
    record = ConnectorConfigurationRecord(
        connector_id=configuration.connector_id,
        ciphertext=configuration.ciphertext,
        updated_at=datetime.now(UTC).isoformat(),
    )
    await session.upsert(table, UpsertCommand(
        key=ConnectorConfigurationKey(connector_id=configuration.connector_id), row=record,
    ))
    return await _changed(session, configuration.connector_id)


async def _changed(session: DatabaseSession, connector_id: str) -> str:
    generation = str(uuid4())
    await session.upsert(CONFIGURATION_GENERATIONS, UpsertCommand(
        key=ConnectorConfigurationKey(connector_id=connector_id),
        row=ConfigurationGeneration(connector_id=connector_id, generation=generation),
    ))
    await append_event_in_session(session, connector_configuration_changed_event(connector_id))
    return generation
