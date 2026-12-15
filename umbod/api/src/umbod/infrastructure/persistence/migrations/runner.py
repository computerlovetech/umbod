from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from umbod.core.persistence.runtime import PersistenceStartupError

from .history import MigrationHistory, Revision


@dataclass(frozen=True)
class Migration:
    revision: Revision
    apply: Callable[[], Awaitable[None]]


class IncompatibleMigrationHistory(PersistenceStartupError):
    pass


@dataclass(frozen=True)
class MigrationStatus:
    applied: tuple[Revision, ...]
    pending: tuple[Revision, ...]


async def migration_status(
    history: MigrationHistory, revisions: tuple[Revision, ...]
) -> MigrationStatus:
    if any(item.version != index for index, item in enumerate(revisions, 1)):
        raise ValueError("Migration versions must be consecutive starting at 1")
    if len({item.name for item in revisions}) != len(revisions):
        raise ValueError("Migration names must be unique")

    try:
        applied = await history.load()
    except ValidationError:
        raise IncompatibleMigrationHistory(
            "Database migration history is malformed"
        ) from None
    if len(applied) > len(revisions):
        raise IncompatibleMigrationHistory(
            "Database migration history is newer than this application"
        )
    if revisions[: len(applied)] != applied:
        raise IncompatibleMigrationHistory(
            "Database migration history does not match this application"
        )

    return MigrationStatus(applied, revisions[len(applied) :])


async def apply_migrations(
    history: MigrationHistory, migrations: tuple[Migration, ...]
) -> tuple[Revision, ...]:
    status = await migration_status(
        history, tuple(step.revision for step in migrations)
    )
    for step in migrations[len(status.applied) :]:
        await step.apply()
        await history.record(step.revision)
    return status.pending
