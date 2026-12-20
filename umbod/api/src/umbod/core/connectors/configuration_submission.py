from collections.abc import Awaitable, Callable


class ConfigurationInvalid(Exception):
    def __init__(self) -> None:
        super().__init__()


class ConfigurationUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__()


async def submit_configuration[C, P, R](
    *,
    prepare: Callable[[], Awaitable[C]],
    validate: Callable[[C], Awaitable[P]],
    commit: Callable[[P], Awaitable[R]],
) -> R:
    candidate = await prepare()
    validated = await validate(candidate)
    return await commit(validated)
