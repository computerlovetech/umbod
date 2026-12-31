from uuid import uuid4

import pytest

from tests.support.explicit_group_grants import register_group_instance
from tests.support.filesystem.managed_grants import (
    ACCESS as _ACCESS, ADMIN as _ADMIN, ISSUER as _ISSUER, issue_target as _agent, shared_namespace as _namespace,
)
from umbod.core.administrator.access import AdministratorAccessDenied
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, DeleteAgentCredential, UpdateAgent, create_agent_credential_service
from umbod.core.credential_expiry import NeverExpires
from umbod.core.filesystem.errors import PolicyUnavailable
from umbod.core.filesystem.models import Principal, PrincipalType
from umbod.core.filesystem.namespaces import (
    NamespaceAccessChange, SaveSharedNamespace,
)
from umbod.core.filesystem.namespaces.models import SharedNamespaceGrant, SharedNamespaceResource
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.filesystem.target_grants import (
    FilesystemGrantConflict, FilesystemGrantManagementService,
    InvalidFilesystemGrant, NamespaceAssignment,
)
from umbod.core.filesystem.activation import filesystem_activation
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantSources, GrantTargetRegistry, TargetPolicy, TargetRegistration
from umbod.core.group_grants.sources import GrantTargetNotFound, StaleGrantSources
from umbod.core.group_grants.store import DatabaseGrantReader, DatabaseGrantStore
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import Database, PersistenceRuntime, ReadSession, TransactionMode


@pytest.fixture
def database(filesystem_runtime: PersistenceRuntime) -> Database:
    return filesystem_runtime.database


@pytest.mark.asyncio
async def test_staged_access_preserves_provenance_and_stronger_current_memberships(database: Database) -> None:
    team = await register_group_instance(database, "team")
    editors = await register_group_instance(database, "editors")
    target = await _agent(database, team, editors)
    view = await _namespace(
        database, "Shared", NamespaceAccessChange(**team.model_dump(), access="read"),
        NamespaceAccessChange(**editors.model_dump(), access="read_write"),
    )
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    policies = await DatabaseNamespaceRegistry(database).list()
    original = await service.read(_ADMIN, target)
    assert original.requires_opt_in
    assert not original.enabled and original.namespaces[0].effective == "none"
    direct = (NamespaceAssignment(namespace_id=view.id, access="read"),)
    staged = await service.replace(
        _ADMIN, target, expected_etag=original.etag,
        enabled=False, node_shares_enabled=False, direct=direct,
    )
    row, = staged.namespaces
    assert (row.description, row.direct, row.effective) == ("Team files", "read", "none")
    assert [(entry.group_id, entry.instance_id, entry.access) for entry in row.inherited] == [
        ("editors", editors.instance_id, "read_write"), ("team", team.instance_id, "read"),
    ]
    enabled = await service.replace(
        _ADMIN, target, expected_etag=staged.etag,
        enabled=True, node_shares_enabled=False, direct=direct,
    )
    assert enabled.namespaces[0].effective == "read_write"
    await create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY).update(_ADMIN, UpdateAgent(
        agent_id=target.target_id, display_name="Bot", memberships=(team,), expected_revision=1,
    ))
    with pytest.raises(FilesystemGrantConflict):
        await service.replace(
            _ADMIN, target, expected_etag=enabled.etag,
            enabled=False, node_shares_enabled=False, direct=(),
        )
    current = await service.read(_ADMIN, target)
    assert current.namespaces[0].effective == current.namespaces[0].direct == "read"
    assert current.namespaces[0].inherited == row.inherited[1:]
    assert await DatabaseNamespaceRegistry(database).list() == policies


@pytest.mark.asyncio
async def test_node_shares_stage_independently_and_fence_stale_namespace_edits(database: Database) -> None:
    target = await _agent(database)
    view = await _namespace(database, "Shared")
    direct = (NamespaceAssignment(namespace_id=view.id, access="read"),)
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, target)
    assert not original.node_shares_enabled
    staged = await service.replace(
        _ADMIN, target, expected_etag=original.etag, enabled=False, node_shares_enabled=True, direct=(),
    )
    assert staged.etag != original.etag
    async with database.read_session() as session:
        assert await filesystem_activation(session, target, registry=DEFAULT_TARGET_REGISTRY) == (False, True)
    with pytest.raises(FilesystemGrantConflict):
        await service.replace(
            _ADMIN, target, expected_etag=original.etag, enabled=True, node_shares_enabled=False, direct=direct,
        )
    assert await service.read(_ADMIN, target) == staged
    active = await service.replace(
        _ADMIN, target, expected_etag=staged.etag, enabled=True, node_shares_enabled=True, direct=direct,
    )
    assert active.enabled and active.node_shares_enabled
    paused = await service.replace(
        _ADMIN, target, expected_etag=active.etag, enabled=False, node_shares_enabled=True, direct=direct,
    )
    async with database.read_session() as session:
        assert await filesystem_activation(session, target, registry=DEFAULT_TARGET_REGISTRY) == (False, True)
    resumed = await service.replace(
        _ADMIN, target, expected_etag=paused.etag, enabled=True, node_shares_enabled=True, direct=direct,
    )
    assert await service.read(_ADMIN, target) == resumed == active
    namespace_only = await service.replace(
        _ADMIN, target, expected_etag=resumed.etag, enabled=True, node_shares_enabled=False, direct=direct,
    )
    assert namespace_only.namespaces == active.namespaces
    assert namespace_only.namespaces[0].effective == "read"
    async with database.read_session() as session:
        assert await filesystem_activation(session, target, registry=DEFAULT_TARGET_REGISTRY) == (True, False)


@pytest.mark.asyncio
async def test_invalid_assignments_and_unprivileged_calls_cannot_change_policy(database: Database) -> None:
    target = await _agent(database)
    registry = DatabaseNamespaceRegistry(database)
    personal = await registry.provision_personal(Principal(type=PrincipalType.USER, issuer=_ISSUER, id="owner"))
    view = await _namespace(database, "Shared")
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, target)
    assert [row.namespace_id for row in original.namespaces] == [view.id]
    unauthorized = AdministratorPrincipal(memberships=())
    missing = GrantTarget(kind="unknown", target_id=uuid4().hex)
    with pytest.raises(AdministratorAccessDenied):
        await service.read(unauthorized, missing)
    with pytest.raises(AdministratorAccessDenied):
        await service.replace(
            unauthorized, missing, expected_etag=original.etag,
            enabled=True, node_shares_enabled=False, direct=(),
        )
    with pytest.raises(GrantTargetNotFound):
        await service.read(_ADMIN, GrantTarget(kind="group", target_id=uuid4().hex))
    valid = NamespaceAssignment(namespace_id=view.id, access="read")
    for invalid in (view.id, personal.id, view.root_node_id, uuid4()):
        direct = (valid, NamespaceAssignment(namespace_id=invalid, access="read_write"))
        with pytest.raises(InvalidFilesystemGrant):
            await service.replace(
                _ADMIN, target, expected_etag=original.etag,
                enabled=True, node_shares_enabled=False, direct=direct,
            )
    assert await service.read(_ADMIN, target) == original


@pytest.mark.asyncio
async def test_issuer_inventory_and_policy_revision_fence_replacement(database: Database) -> None:
    target = await _agent(database)
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    empty = await service.read(_ADMIN, target)
    changed = FilesystemGrantManagementService(database, _ACCESS, "other", registry=DEFAULT_TARGET_REGISTRY)
    with pytest.raises(FilesystemGrantConflict):
        await changed.replace(
            _ADMIN, target, expected_etag=empty.etag,
            enabled=True, node_shares_enabled=False, direct=(),
        )
    view = await _namespace(database, "Team")
    with pytest.raises(FilesystemGrantConflict):
        await service.replace(
            _ADMIN, target, expected_etag=empty.etag,
            enabled=True, node_shares_enabled=False, direct=(),
        )
    current = await service.read(_ADMIN, target)
    await DatabaseNamespaceRegistry(database).save(
        view.id, SaveSharedNamespace(expected_revision=view.revision, name="Renamed"), _ISSUER,
    )
    with pytest.raises(FilesystemGrantConflict):
        await service.replace(
            _ADMIN, target, expected_etag=current.etag,
            enabled=True, node_shares_enabled=False, direct=(),
        )
    assert not (await service.read(_ADMIN, target)).enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", ["conflicting", "foreign", "root", "orphan"])
async def test_corrupt_direct_bundles_never_retarget_or_get_replaced(database: Database, corruption: str) -> None:
    target = await _agent(database)
    view = await _namespace(database, "Team")
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    original = await service.read(_ADMIN, target)
    resource = SharedNamespaceResource(
        kind="shared_namespace_access", issuer="other" if corruption == "foreign" else _ISSUER,
        namespace_id=uuid4() if corruption == "orphan" else view.id,
        root_node_id=uuid4() if corruption == "root" else view.root_node_id,
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = DatabaseGrantStore(session, resource.kind, SharedNamespaceGrant, registry=DEFAULT_TARGET_REGISTRY)
        await store.add(SharedNamespaceGrant(target=target, resource=resource, action="read"))
        if corruption == "conflicting":
            await store.add(SharedNamespaceGrant(target=target, resource=resource, action="read_write"))
    with pytest.raises(PolicyUnavailable):
        await service.read(_ADMIN, target)
    rejection = PolicyUnavailable if corruption == "conflicting" else FilesystemGrantConflict
    with pytest.raises(rejection):
        await service.replace(
            _ADMIN, target, expected_etag=original.etag,
            enabled=True, node_shares_enabled=False, direct=(),
        )
    async with database.read_session() as session:
        assert await filesystem_activation(session, target, registry=DEFAULT_TARGET_REGISTRY) == (False, False)


class _ServiceAdapter:
    kind = "service_test"
    policy = TargetPolicy(administration="replacement", domains=frozenset({"filesystem"}), opt_in=frozenset())

    def __init__(self, *groups: GroupInstance) -> None:
        self._groups = groups

    def registration(self) -> TargetRegistration:
        return TargetRegistration(self.kind, self.policy, self.resolve, None, None)

    async def resolve(self, session: ReadSession, target: GrantTarget) -> GrantSources:
        return GrantSources(target, self._groups)


@pytest.mark.asyncio
async def test_recreated_group_id_cannot_supply_a_stale_instance(database: Database) -> None:
    current = await register_group_instance(database, "team")
    stale = GroupInstance(group_id=current.group_id, instance_id=uuid4().hex)
    await _namespace(database, "Team", NamespaceAccessChange(**current.model_dump(), access="read_write"))
    target = GrantTarget(kind="service_test", target_id=uuid4().hex)
    registry = GrantTargetRegistry((_ServiceAdapter(stale).registration(),))
    with pytest.raises(StaleGrantSources):
        await FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=registry).read(_ADMIN, target)


@pytest.mark.asyncio
async def test_permanent_removal_clears_only_the_exact_typed_target(database: Database) -> None:
    issued = await create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY).create(
        _ADMIN, CreateAgent(display_name="Agent", memberships=(), expires_at=NeverExpires.NEVER),
    )
    agent = GrantTarget(kind="agent", target_id=issued.metadata.agent_id)
    other = GrantTarget(kind="service_test", target_id=agent.target_id)
    registry = GrantTargetRegistry((*DEFAULT_TARGET_REGISTRY.adapters, _ServiceAdapter().registration()))
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=registry)
    view = await _namespace(database, "Shared")
    direct = (NamespaceAssignment(namespace_id=view.id, access="read"),)
    other_state = await service.read(_ADMIN, other)
    assert other_state.enabled and not other_state.requires_opt_in
    assert not other_state.node_shares_enabled
    with pytest.raises(InvalidFilesystemGrant):
        await service.replace(
            _ADMIN, other, expected_etag=other_state.etag,
            enabled=False, node_shares_enabled=True, direct=(),
        )
    saved = await service.replace(
        _ADMIN, other, expected_etag=other_state.etag,
        enabled=True, node_shares_enabled=True, direct=direct,
    )
    assert saved.node_shares_enabled
    async with database.read_session() as session:
        assert await filesystem_activation(session, other, registry=registry) == (True, True)
    current = await service.read(_ADMIN, agent)
    assert not current.node_shares_enabled
    assert not current.enabled and current.namespaces[0].direct == "none"
    active = await service.replace(
        _ADMIN, agent, expected_etag=current.etag,
        enabled=True, node_shares_enabled=True, direct=direct,
    )
    credentials = create_agent_credential_service(database, _ACCESS, registry=DEFAULT_TARGET_REGISTRY)
    await credentials.revoke(_ADMIN, agent.target_id)
    assert await service.read(_ADMIN, agent) == active
    await credentials.delete_revoked(
        _ADMIN, DeleteAgentCredential(agent_id=agent.target_id, credential_id=issued.metadata.credential_id),
    )
    async with database.read_session() as session:
        reader = DatabaseGrantReader(session, "shared_namespace_access", SharedNamespaceGrant, registry=DEFAULT_TARGET_REGISTRY)
        assert not await reader.list_for_target(agent)
        assert await filesystem_activation(session, agent, registry=registry) == (False, False)
    assert await service.read(_ADMIN, other) == saved
