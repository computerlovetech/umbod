from umbod.core.persistence import DatabaseSession

from .models import GrantTarget
from .registry import GrantTargetRegistry
from .sources import GrantTargetNotFound
from .store import delete_explicit_grants_for_target


async def delete_target_grants_in_session(
    session: DatabaseSession,
    target: GrantTarget,
    *, registry: GrantTargetRegistry,
) -> None:
    from umbod.core.filesystem.stores.access_control import retire_managed_access
    from umbod.core.permissions.stores.capability_grants import (
        delete_capability_grants_for_target,
    )

    from umbod.core.system_settings.target_exposure import remove_target_exposure

    adapter = registry.adapter(target)
    if adapter.policy.administration != "replacement":
        raise GrantTargetNotFound
    await retire_managed_access(session, target)
    await remove_target_exposure(session, target, registry=registry)
    await delete_capability_grants_for_target(session, target)
    await delete_explicit_grants_for_target(session, target, registry=registry)
