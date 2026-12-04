import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from psycopg_pool import PoolTimeout

from umbod.core.persistence import PersistenceBusyError

from .discovery_execution import ConfiguredConnectorRefresher


class PeriodicDiscoveryOperations:
    def __init__(self, refresher: ConfiguredConnectorRefresher) -> None:
        self._refresher = refresher

    async def list_connector_ids(self) -> tuple[str, ...]:
        with _map_persistence_busy():
            return await self._refresher.list_connector_ids()

    async def refresh_listed(self, connector_ids: tuple[str, ...], force: bool) -> None:
        with _map_persistence_busy():
            await self._refresher.refresh_listed(connector_ids, force)


@contextmanager
def _map_persistence_busy() -> Iterator[None]:
    try:
        yield
    except PersistenceBusyError:
        raise
    except Exception as error:
        if not _is_persistence_busy(error):
            raise
        raise PersistenceBusyError("Persistence is busy") from error


def _is_persistence_busy(error: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return all(_is_persistence_busy(child) for child in error.exceptions)
    if isinstance(error, sqlite3.OperationalError):
        primary_code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        return primary_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return isinstance(error, (PersistenceBusyError, PoolTimeout))
