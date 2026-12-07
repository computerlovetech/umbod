import asyncio

from psycopg import Error
from psycopg_pool import PoolTimeout

from umbod.core.persistence import (
    Database,
    PersistenceBusyError,
    PersistenceOperationError,
    PersistenceReadiness,
)
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.async_lifecycle import complete_cleanup
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
from umbod.infrastructure.persistence.postgresql.factories import create_postgresql_pool
from umbod.infrastructure.persistence.postgresql.schema_preparation import (
    prepare_postgresql_application_schema,
)


class PostgreSQLPersistenceRuntime:
    def __init__(self, dsn: str, *, schema: str) -> None:
        self._schema = schema
        try:
            self._pool = create_postgresql_pool(dsn)
        except ValueError:
            raise PersistenceStartupError(
                "Invalid PostgreSQL connection settings"
            ) from None
        self._database = PostgreSQLDatabase(self._pool, schema=schema)
        self._lock = asyncio.Lock()
        self._ready = False
        self._closed = False

    @property
    def database(self) -> Database:
        return self._database

    @property
    def readiness(self) -> PersistenceReadiness:
        return self

    async def ensure_ready(self) -> None:
        async with self._lock:
            if self._closed:
                raise RuntimeError("PostgreSQL persistence runtime is closed")
            if self._ready:
                return
            try:
                await self._start()
            except BaseException:
                await self._close()
                raise
            self._ready = True

    async def _start(self) -> None:
        try:
            await self._pool.open(wait=True, timeout=5.0)
        except PoolTimeout:
            raise PersistenceStartupError(
                "PostgreSQL connection did not become ready; check the server and credentials"
            ) from None
        try:
            await prepare_postgresql_application_schema(self._database, self._schema)
        except ValueError:
            raise PersistenceStartupError(
                "PostgreSQL application schema is incompatible"
            ) from None
        except (Error, PersistenceOperationError, PersistenceBusyError) as error:
            driver_error = error if isinstance(error, Error) else error.__context__
            sqlstate = driver_error.sqlstate if isinstance(driver_error, Error) else None
            raise PersistenceStartupError(
                f"PostgreSQL application schema setup failed ({sqlstate or 'driver error'}); "
                "check that the schema exists and the runtime role can manage its objects"
            ) from None

    async def shutdown(self) -> None:
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        if not self._closed:
            self._closed = True
            await complete_cleanup(self._pool.close())
