from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from pydantic_monty import AsyncMonty, MontyError

from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator, DraftValidatorStartupUnavailable

from .draft_validator import MontyDraftSourceValidator
from .sandbox import MontyPortableSandbox, portable_sdk_mount


__all__ = ["MontyDraftSourceValidator", "MontyPortableSandbox", "open_portable_draft_validator", "portable_sdk_mount"]


@asynccontextmanager
async def open_portable_draft_validator(
    *, max_processes: int, deadline_seconds: float,
) -> AsyncIterator[DraftSourceValidator]:
    async with AsyncExitStack() as startup:
        try:
            mount = startup.enter_context(portable_sdk_mount())
            pool = await _open_draft_pool(startup, max_processes)
            validator = MontyDraftSourceValidator(pool, mount, deadline_seconds)
        except OSError as error:
            raise DraftValidatorStartupUnavailable() from error
        yield validator


async def _open_draft_pool(startup: AsyncExitStack, max_processes: int) -> AsyncMonty:
    pool = AsyncMonty(max_processes=max_processes)
    try:
        return await startup.enter_async_context(pool)
    except (MontyError, RuntimeError) as error:
        raise DraftValidatorStartupUnavailable() from error
