import pytest

from umbod.infrastructure.persistence.migrations import (
    IncompatibleMigrationHistory,
    Migration,
    Revision,
    apply_migrations,
    migration_status,
)

FIRST = Revision(version=1, name="first")
SECOND = Revision(version=2, name="second")


class MemoryHistory:
    def __init__(self, revisions: tuple[Revision, ...]) -> None:
        self.revisions = revisions

    async def load(self) -> tuple[Revision, ...]:
        return self.revisions

    async def record(self, revision: Revision) -> None:
        self.revisions += (revision,)


@pytest.mark.asyncio
async def test_status_distinguishes_the_recorded_prefix_and_pending_suffix() -> None:
    history = MemoryHistory((FIRST,))
    status = await migration_status(history, (FIRST, SECOND))
    assert status.applied == (FIRST,)
    assert status.pending == (SECOND,)
    assert history.revisions == (FIRST,)


@pytest.mark.asyncio
async def test_only_pending_steps_run_in_order_and_reopening_is_idle() -> None:
    history = MemoryHistory(())
    observed: list[tuple[Revision, ...]] = []

    async def observe() -> None:
        observed.append(history.revisions)

    plan = (Migration(FIRST, observe), Migration(SECOND, observe))
    assert await apply_migrations(history, plan) == (FIRST, SECOND)
    assert await apply_migrations(history, plan) == ()
    assert observed == [(), (FIRST,)]
    assert history.revisions == (FIRST, SECOND)


async def unexpected_step() -> None:
    pytest.fail("No migration should run")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "existing", [(SECOND,), (Revision(version=1, name="other"),), (FIRST, SECOND)]
)
async def test_divergent_or_newer_history_blocks_migration(
    existing: tuple[Revision, ...],
) -> None:
    history = MemoryHistory(existing)
    with pytest.raises(IncompatibleMigrationHistory):
        await apply_migrations(history, (Migration(FIRST, unexpected_step),))
    assert history.revisions == existing


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "last", [FIRST, Revision(version=3, name="gap"), Revision(version=2, name="first")]
)
async def test_invalid_plan_is_rejected_before_first_step(last: Revision) -> None:
    with pytest.raises(ValueError, match="Migration"):
        await apply_migrations(
            MemoryHistory(()),
            (Migration(FIRST, unexpected_step), Migration(last, unexpected_step)),
        )


@pytest.mark.asyncio
async def test_failed_pending_step_is_not_recorded() -> None:
    history = MemoryHistory((FIRST,))

    async def fail() -> None:
        raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        await apply_migrations(
            history, (Migration(FIRST, unexpected_step), Migration(SECOND, fail))
        )
    assert history.revisions == (FIRST,)
