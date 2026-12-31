from uuid import uuid4

import pytest

from tests.support.filesystem.managed_grants import ACCESS, ADMIN, ISSUER, issue_target
from tests.umbod.core.filesystem.test_database_persistence import FailingCommitDatabase
from tests.umbod.core.permissions.connector_grants.service_target import NonLoginAdapter
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService, InvalidFilesystemGrant
from umbod.core.group_grants.gates import explicit_opt_ins, set_marker
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, TargetPolicy
from umbod.core.persistence import PersistenceRuntime, TransactionMode


@pytest.mark.asyncio
async def test_mixed_consent_ignores_legacy_flags_and_retires_them_only_on_commit(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    target = await issue_target(database)
    registry = DEFAULT_TARGET_REGISTRY
    markers = {"filesystem", "filesystem_node_shares", "filesystem_node_shares_v2", "skills"}
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for marker in markers:
            await set_marker(session, target, marker, True, registry=registry)
    service = FilesystemGrantManagementService(database, ACCESS, ISSUER, registry=registry)
    state = await service.read(ADMIN, target)
    assert not state.enabled and state.node_shares_enabled and state.node_share_control
    failing = FilesystemGrantManagementService(
        FailingCommitDatabase(database, cancelled=False), ACCESS, ISSUER, registry=registry,
    )
    with pytest.raises(RuntimeError, match="injected transaction failure"):
        await failing.replace(
            ADMIN, target, expected_etag=state.etag, enabled=True, node_shares_enabled=False, direct=(),
        )
    assert await service.read(ADMIN, target) == state
    async with database.read_session() as session:
        assert await explicit_opt_ins(session, target, registry=registry) == markers
    await service.replace(
        ADMIN, target, expected_etag=state.etag, enabled=True, node_shares_enabled=False, direct=(),
    )
    async with database.read_session() as session:
        assert await explicit_opt_ins(session, target, registry=registry) == {"filesystem_v2", "skills"}


@pytest.mark.asyncio
async def test_custom_recipient_can_require_filesystem_consent_without_node_share_control(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    adapter = NonLoginAdapter()
    adapter.policy = TargetPolicy(
        administration="replacement", domains=frozenset({"filesystem"}),
        opt_in=frozenset({"filesystem"}), node_share_control=False,
    )
    registry = GrantTargetRegistry((adapter.registration(),))
    target = await adapter.create(database, uuid4().hex, ())
    service = FilesystemGrantManagementService(database, ACCESS, ISSUER, registry=registry)
    initial = await service.read(ADMIN, target)
    assert not initial.enabled and initial.node_shares_enabled and not initial.node_share_control
    with pytest.raises(InvalidFilesystemGrant, match="Invalid node shares opt-in"):
        await service.replace(
            ADMIN, target, expected_etag=initial.etag, enabled=True, node_shares_enabled=False, direct=(),
        )
    saved = await service.replace(
        ADMIN, target, expected_etag=initial.etag, enabled=True, node_shares_enabled=True, direct=(),
    )
    assert saved.enabled and saved.node_shares_enabled and not saved.node_share_control
    async with database.read_session() as session:
        assert await explicit_opt_ins(session, target, registry=registry) == {"filesystem_v2"}
