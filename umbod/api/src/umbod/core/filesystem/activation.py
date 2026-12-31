from umbod.core.group_grants.gates import explicit_opt_ins, revoke_markers, set_marker
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.persistence import DatabaseSession, ReadSession


_FILESYSTEM = "filesystem_v2"
_NODE_SHARES = "filesystem_node_shares_v2"
_LEGACY = ("filesystem", "filesystem_node_shares")


class InvalidFilesystemGrant(ValueError):
    pass


async def filesystem_activation(
    session: ReadSession, target: GrantTarget, *, registry: GrantTargetRegistry,
) -> tuple[bool, bool]:
    policy = registry.require_recipient(target, "filesystem")
    if not policy.node_share_control and "filesystem" not in policy.opt_in:
        return True, True
    markers = await explicit_opt_ins(session, target, registry=registry)
    enabled = "filesystem" not in policy.opt_in or _FILESYSTEM in markers
    return enabled, not policy.node_share_control or _NODE_SHARES in markers


async def replace_activation(
    session: DatabaseSession, target: GrantTarget, *, previous: tuple[bool, bool],
    enabled: bool, node_shares_enabled: bool, registry: GrantTargetRegistry,
) -> None:
    policy = registry.require_recipient(target, "filesystem")
    if not isinstance(enabled, bool) or not (enabled or "filesystem" in policy.opt_in):
        raise InvalidFilesystemGrant("Invalid filesystem opt-in")
    if not isinstance(node_shares_enabled, bool) or (not node_shares_enabled and not policy.node_share_control):
        raise InvalidFilesystemGrant("Invalid node shares opt-in")
    await revoke_markers(session, target, _LEGACY, registry=registry)
    if previous[0] != enabled:
        await set_marker(session, target, _FILESYSTEM, enabled, registry=registry)
    if policy.node_share_control and previous[1] != node_shares_enabled:
        await set_marker(session, target, _NODE_SHARES, node_shares_enabled, registry=registry)
