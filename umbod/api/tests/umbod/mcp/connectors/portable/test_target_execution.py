from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from umbod_sdk.connectors.api.targets import TargetKindId

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable import PortableExecutionError
from umbod.core.connectors.portable.contracts import PortableManifest
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.managed.pinned_source import EffectivePortablePin
from umbod.core.connectors.portable.managed.target_inventory import InventoryRegistry
from umbod.core.connectors.portable.targets import OFFLINE_HTTP, TargetCall, TargetKind
from umbod.core.persistence import ReadSession
from umbod.mcp.connectors.portable.target_execution import ExecutionTarget, ExecutionTargets


@dataclass(frozen=True)
class _Version:
    version: UUID
    available: bool


@dataclass(frozen=True)
class _Snapshot:
    pin: EffectivePortablePin
    configured: dict[str, _Version]
    ready: bool

    @property
    def active_revision_id(self) -> UUID:
        return self.pin.revision.revision_id


def _target(kind: str, snapshot: _Snapshot) -> ExecutionTarget[_Snapshot]:
    async def read(_session: ReadSession, _connector_id: UUID) -> _Snapshot:
        return snapshot

    runtime_kind: TargetKind[_Snapshot, str] = TargetKind(TargetKindId(kind), _Snapshot)
    return ExecutionTarget(
        replace(HTTP_INVENTORY, kind=TargetKindId(kind)), f"{kind}_versions", read,
        lambda _connector_id, state, _current: lambda _manifest: TargetCall(runtime_kind, state),
    )


@pytest.mark.asyncio
async def test_admission_checks_every_pin_and_preserves_distinct_versions_for_shared_ids() -> None:
    pin = EffectivePortablePin(DraftReceipt(uuid4(), uuid4(), "0" * 64), "profile")
    one = _Snapshot(pin, {"shared": _Version(uuid4(), True)}, True)
    two = _Snapshot(pin, {"shared": _Version(uuid4(), True)}, True)
    left, right = _target("lookup", one), _target("search", two)
    registry = ExecutionTargets(InventoryRegistry((left.key, right.key)), (left, right))
    with pytest.raises(ValueError, match="approval fields"):
        replace(registry, entries=(left, replace(right, approval_field=left.approval_field)))
    with pytest.raises(ValueError, match="Incomplete"):
        replace(registry, entries=(left, replace(right, key=replace(right.key))))
    persistence = await prepared_inmemory_runtime()
    try:
        async with persistence.database.read_session() as session:
            connector_id = uuid4()
            admitted = await registry.admit(session, connector_id, pin)
            assert {item.strategy.approval_field: item.versions for item in admitted} == {
                "lookup_versions": {"shared": str(one.configured["shared"].version)},
                "search_versions": {"shared": str(two.configured["shared"].version)},
            }
            async def current() -> bool:
                return True

            manifest = PortableManifest(
                manifest_version=2, connector_id="example", display_name="Example", description="Test",
                capability_description="Read", configuration_schema={}, configuration_check_handler_id="configuration_check",
                tools=[], http_targets={},
            )
            calls = [item.binding(connector_id, current)(manifest) for item in admitted]
            assert [(call.kind.kind_id, call.invocation) for call in calls] == [("lookup", one), ("search", two)]
            wrong = replace(left, bind=lambda _id, _snapshot, _current: OFFLINE_HTTP)
            mismatched = await replace(registry, entries=(wrong, right)).admit(session, connector_id, pin)
            with pytest.raises(PortableExecutionError, match="Mismatched"):
                mismatched[0].binding(connector_id, current)(manifest)
            for invalid in (replace(two, ready=False), replace(two, pin=replace(pin, profile_id="other"))):
                changed = replace(right, read=_target("search", invalid).read)
                assert not await replace(registry, entries=(left, changed)).admit(session, connector_id, pin)
    finally:
        await persistence.shutdown()
