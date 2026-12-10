from typing import Literal, cast
from uuid import UUID, uuid4

from pydantic import SecretStr

from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    Field,
    InsertCommand,
    NoFilter,
    OrderBy,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    TransactionMode,
    Unordered,
)

from .github_app_connections import (
    GitHubAppConnection,
    GitHubAppConnectionDefinition,
    GitHubAppConnectionFailure,
    GitHubAppCredentials,
)
from .github_app_private_key_port import GitHubAppPrivateKeyStore
from .github_app_schema import (
    CONNECTION_ID,
    GITHUB_APP_CONNECTION_TABLE,
    GitHubAppConnectionRow,
)

_STORAGE_ERRORS = (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
_UNAVAILABLE = GitHubAppConnectionFailure.STORAGE_UNAVAILABLE
_NOT_FOUND = GitHubAppConnectionFailure.NOT_FOUND
_ORDER = OrderBy((cast(Field[GitHubAppConnectionRow, object], CONNECTION_ID),))


def _connection(row: GitHubAppConnectionRow) -> GitHubAppConnection:
    return GitHubAppConnection(id=UUID(row.id), **row.definition.model_dump())


class DatabaseGitHubAppConnections:
    def __init__(
        self, database: Database, private_keys: GitHubAppPrivateKeyStore
    ) -> None:
        self._database = database
        self._private_keys = private_keys

    async def list_connections(
        self,
    ) -> tuple[GitHubAppConnection, ...] | GitHubAppConnectionFailure:
        try:
            async with self._database.read_session() as session:
                rows = await session.find_many(
                    GITHUB_APP_CONNECTION_TABLE, Query(NoFilter(), AllFields(), _ORDER)
                )
        except _STORAGE_ERRORS:
            return _UNAVAILABLE
        return tuple(_connection(row) for row in rows)

    async def get_connection(
        self, connection_id: str
    ) -> GitHubAppConnection | GitHubAppConnectionFailure:
        row = await self._find(connection_id)
        if isinstance(row, GitHubAppConnectionFailure):
            return row
        return _connection(row)

    async def create(
        self, definition: GitHubAppConnectionDefinition, private_key: SecretStr
    ) -> GitHubAppConnection | GitHubAppConnectionFailure:
        connection_id = uuid4()
        written = await self._private_keys.save(connection_id, private_key)
        if written is not True:
            return written
        row = GitHubAppConnectionRow(id=str(connection_id), definition=definition)
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                inserted = await session.insert(
                    GITHUB_APP_CONNECTION_TABLE, InsertCommand(row=row)
                )
        except _STORAGE_ERRORS:
            return _UNAVAILABLE
        return _connection(row) if inserted else _UNAVAILABLE

    async def replace_key(
        self, connection_id: str, private_key: SecretStr
    ) -> Literal[True] | GitHubAppConnectionFailure:
        row = await self._find(connection_id)
        if isinstance(row, GitHubAppConnectionFailure):
            return row
        return await self._private_keys.save(UUID(row.id), private_key)

    async def credentials(
        self, connection_id: str
    ) -> GitHubAppCredentials | GitHubAppConnectionFailure:
        row = await self._find(connection_id)
        if isinstance(row, GitHubAppConnectionFailure):
            return row
        private_key = await self._private_keys.load(UUID(row.id))
        if isinstance(private_key, GitHubAppConnectionFailure):
            return private_key
        return GitHubAppCredentials(connection=row.definition, private_key=private_key)

    async def _find(
        self, connection_id: str
    ) -> GitHubAppConnectionRow | GitHubAppConnectionFailure:
        try:
            async with self._database.read_session() as session:
                row = await session.find_one(
                    GITHUB_APP_CONNECTION_TABLE,
                    Query(
                        Equals(CONNECTION_ID, connection_id), AllFields(), Unordered()
                    ),
                )
        except _STORAGE_ERRORS:
            return _UNAVAILABLE
        return row if row is not None else _NOT_FOUND
