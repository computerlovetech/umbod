from typing import Protocol

from .models import ActionT, Grant, GrantTarget, ResourceT


class GrantReader(Protocol[ResourceT, ActionT]):
    async def list_for_target(
        self, target: GrantTarget
    ) -> tuple[Grant[ResourceT, ActionT], ...]: ...
