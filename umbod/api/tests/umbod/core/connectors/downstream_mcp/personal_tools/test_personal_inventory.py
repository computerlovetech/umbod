from tests.support.personal_renewal import UnsupportedRenewal
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError
from typing import Literal
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from tests.support.personal_discovery_events import events
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_audit import KeyT, ResultT, RowT
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import InventoryTransport, approved_tool, replace_policy
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.models import DiscoveredTool, DiscoveredToolWithOutputSchema, ToolIdentity
from umbod.core.connectors.downstream_mcp.personal.connections import CanonicalPrincipal, PersonalConnectionKey
from umbod.core.connectors.downstream_mcp.personal.tools.runtime_models import PersonalRuntimeTarget, PersonalRuntimeUnavailable, PersonalToolInventory
from umbod.core.connectors.downstream_mcp.personal.tools import AdmitPersonalTool, MissingInventoryRevision, PersonalToolDiscoveryService, PersonalToolObservation, PresentInventoryRevision, SavePersonalToolObservation
from umbod.core.connectors.downstream_mcp.personal.tools.activation import PersonalToolReview
from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery
from umbod.core.connectors.downstream_mcp.stores.personal_tools_schema import PERSONAL_TOOL_OBSERVATION_TABLE, PersonalToolObservationRecord, PersonalToolObservationRecordKey
from umbod.core.persistence import AllFields, DatabaseSession, NoFilter, PersistenceDecodingError, PersistenceOperationError, Query, Table, TransactionMode, Unordered, UpsertCommand

__all__ = ["runtime_case"]


def discovery(case: RuntimeCase, tools: tuple[DiscoveredTool, ...]) -> PersonalToolDiscoveryService:
    return PersonalToolDiscoveryService(case.bundle.personal_runtime_credentials, case.bundle.personal_tool_access, InventoryTransport(tools), lambda: case.query.now, renewal=UnsupportedRenewal())


async def observation_row(case: RuntimeCase) -> PersonalToolObservationRecord:
    async with case.database.session(mode=TransactionMode.READ_WRITE) as session:
        rows = await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()))
    return rows[0]


async def replace_document(case: RuntimeCase, document: str) -> None:
    key = PersonalToolObservationRecordKey(namespace=case.query.key.principal.namespace, subject=case.query.key.principal.subject, connector_id=case.query.key.connector_id)
    async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=PersonalToolObservationRecord(**key.model_dump(), document=document)))


@pytest.mark.asyncio
async def test_rediscovery_adds_private_tools_but_does_not_authorize_execution(runtime_case: RuntimeCase) -> None:
    access = runtime_case.bundle.personal_tool_access
    assert (await access.admit_discovery(runtime_case.query)).inventory_revision == MissingInventoryRevision(kind="missing")
    assert await read_available(runtime_case.bundle, runtime_case.query) == ()
    first = approved_tool("read")
    await discovery(runtime_case, (first,)).discover(runtime_case.query)
    before = await read_available(runtime_case.bundle, runtime_case.query)
    assert tuple(record.tool for record in before) == (first,)
    result = await discovery(runtime_case, (first, approved_tool("future"))).discover(runtime_case.query)
    after = await read_available(runtime_case.bundle, runtime_case.query)
    assert result.tool_count == 2
    assert tuple(record.tool.identity.downstream_name for record in after) == ("read", "future")
    assert after[0].inventory_revision != before[0].inventory_revision
    assert not (await runtime_case.bundle.catalogs.get(ConnectorIdQuery(connector_id="personal"))).found
    for record in after:
        with pytest.raises(PersonalRuntimeUnavailable):
            await access.admit(AdmitPersonalTool(
                query=runtime_case.query,
                identity=CapabilityIdentity(connector_kind="downstream_mcp", connector_id="personal", capability_kind="tool", capability_key=record.tool.identity.downstream_name),
                inventory_revision=record.inventory_revision, fingerprint=record.fingerprint,
            ))


@pytest.mark.asyncio
async def test_admin_policy_replacement_cannot_invalidate_private_inventory(runtime_case: RuntimeCase) -> None:
    await discovery(runtime_case, (approved_tool("read"),)).discover(runtime_case.query)
    before = await read_available(runtime_case.bundle, runtime_case.query)
    await replace_policy(runtime_case, (approved_tool("unrelated"),))
    await replace_policy(runtime_case, ())
    assert await read_available(runtime_case.bundle, runtime_case.query) == before


class BlockingInventory:
    def __init__(self, tools: tuple[DiscoveredTool, ...]) -> None:
        self.tools = tools
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def list_tools(self, target: PersonalRuntimeTarget) -> PersonalToolInventory:
        self.started.set()
        await self.release.wait()
        return PersonalToolInventory(tools=self.tools)


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", ("missing", "current", "unsupported"))
async def test_overlapping_discoveries_cannot_overwrite_completed_inventory(runtime_case: RuntimeCase, existing: str) -> None:
    if existing != "missing":
        await discovery(runtime_case, (approved_tool("initial"),)).discover(runtime_case.query)
    if existing == "unsupported":
        cipher = AuthenticatedTextCipher("runtime-secret")
        document = json.loads(cipher.decrypt((await observation_row(runtime_case)).document))
        document["version"] = 2
        await replace_document(runtime_case, cipher.encrypt(json.dumps(document)))
    blocked = BlockingInventory((approved_tool("older"),))
    service = PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, blocked, lambda: runtime_case.query.now, renewal=UnsupportedRenewal())
    pending = asyncio.create_task(service.discover(runtime_case.query))
    await blocked.started.wait()
    await discovery(runtime_case, (approved_tool("newer"),)).discover(runtime_case.query)
    review = PersonalToolReview(connector_id="personal", namespace="trusted")
    catalogue = await runtime_case.bundle.personal_tool_administration.review(review)
    winner = await read_available(runtime_case.bundle, runtime_case.query)
    blocked.release.set()
    with pytest.raises(PersonalRuntimeUnavailable):
        await pending
    assert await read_available(runtime_case.bundle, runtime_case.query) == winner
    assert winner[0].tool.identity.downstream_name == "newer"
    assert await runtime_case.bundle.personal_tool_administration.review(review) == catalogue


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ("cancelled", "invalid_schema"))
async def test_failed_discovery_preserves_previous_inventory(runtime_case: RuntimeCase, failure: str) -> None:
    await discovery(runtime_case, (approved_tool("initial"),)).discover(runtime_case.query)
    before = await read_available(runtime_case.bundle, runtime_case.query)
    review = PersonalToolReview(connector_id="personal", namespace="trusted")
    catalogue = await runtime_case.bundle.personal_tool_administration.review(review)
    blocked = BlockingInventory((approved_tool("replacement"),))
    service = PersonalToolDiscoveryService(runtime_case.bundle.personal_runtime_credentials, runtime_case.bundle.personal_tool_access, blocked, lambda: runtime_case.query.now, renewal=UnsupportedRenewal())
    pending = asyncio.create_task(service.discover(runtime_case.query))
    await blocked.started.wait()
    if failure == "cancelled":
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        blocked.tools = (approved_tool("invalid").model_copy(update={"input_schema": {"$ref": "https://example.org/schema"}}),)
        blocked.release.set()
        with pytest.raises(PersonalRuntimeUnavailable):
            await pending
    assert await read_available(runtime_case.bundle, runtime_case.query) == before
    assert await runtime_case.bundle.personal_tool_administration.review(review) == catalogue


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidity", ("duplicate", "foreign", "oversized", "nonfinite", "output_reference"))
async def test_invalid_inventory_cannot_replace_valid_cache(runtime_case: RuntimeCase, invalidity: str) -> None:
    await discovery(runtime_case, (approved_tool("initial"),)).discover(runtime_case.query)
    before = await observation_row(runtime_case)
    tool = approved_tool("replacement")
    tools = (tool,)
    if invalidity == "duplicate":
        tools = (tool, tool)
    elif invalidity == "foreign":
        tools = (tool.model_copy(update={"identity": ToolIdentity(connector_id="foreign", downstream_name="replacement")}),)
    elif invalidity == "oversized":
        tools = (tool.model_copy(update={"description": "x" * 131072}),)
    elif invalidity == "nonfinite":
        tools = (tool.model_copy(update={"meta": {"value": float("nan")}}),)
    else:
        tools = (DiscoveredToolWithOutputSchema(**tool.model_dump(exclude={"output_schema_status"}), output_schema={"$ref": "https://example.org/schema"}),)
    with pytest.raises(PersonalRuntimeUnavailable):
        await discovery(runtime_case, tools).discover(runtime_case.query)
    assert await observation_row(runtime_case) == before


@pytest.mark.asyncio
async def test_inventory_count_is_bounded_at_private_save_boundary(runtime_case: RuntimeCase) -> None:
    admission = await runtime_case.bundle.personal_tool_access.admit_discovery(runtime_case.query)
    with pytest.raises(ValidationError):
        SavePersonalToolObservation(query=runtime_case.query, binding=admission.binding, expected_inventory_revision=MissingInventoryRevision(kind="missing"), tools=tuple(approved_tool(str(index)) for index in range(257)), expires_at=admission.binding.inventory_expires_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidity", ("old_version", "missing_version", "invalid_schema"))
async def test_unsupported_inventory_requires_fresh_explicit_discovery(runtime_case: RuntimeCase, invalidity: str) -> None:
    await discovery(runtime_case, (approved_tool("read"),)).discover(runtime_case.query)
    cipher = AuthenticatedTextCipher("runtime-secret")
    row = await observation_row(runtime_case)
    observation = PersonalToolObservation.model_validate_json(cipher.decrypt(row.document))
    invalid = observation.model_dump(mode="json")
    if invalidity == "old_version":
        invalid["version"] = 2
    elif invalidity == "missing_version":
        del invalid["version"]
    else:
        invalid["tools"][0]["input_schema"] = {"type": "invalid"}
    await replace_document(runtime_case, cipher.encrypt(json.dumps(invalid)))
    access = runtime_case.bundle.personal_tool_access
    assert await read_available(runtime_case.bundle, runtime_case.query) == ()
    assert (await access.admit_discovery(runtime_case.query)).inventory_revision == MissingInventoryRevision(kind="missing")
    await discovery(runtime_case, (approved_tool("new"),)).discover(runtime_case.query)
    assert (await read_available(runtime_case.bundle, runtime_case.query))[0].tool.identity.downstream_name == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidity", ("ciphertext", "malformed", "invalid_json", "nonobject", "foreign_owner", "foreign_old_owner"))
async def test_invalid_encrypted_inventory_fails_closed(runtime_case: RuntimeCase, invalidity: str) -> None:
    tool = approved_tool("private")
    await discovery(runtime_case, (tool,)).discover(runtime_case.query)
    admission = await runtime_case.bundle.personal_tool_access.admit_discovery(runtime_case.query)
    command = SavePersonalToolObservation(query=runtime_case.query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision, tools=(tool,), expires_at=admission.binding.inventory_expires_at)
    cipher = AuthenticatedTextCipher("runtime-secret")
    row = await observation_row(runtime_case)
    assert "private" not in row.document
    observation = PersonalToolObservation.model_validate_json(cipher.decrypt(row.document))
    if invalidity in ("foreign_owner", "foreign_old_owner"):
        key = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="foreign"), connector_id="personal")
        updates: dict[str, object] = {"key": key}
        if invalidity == "foreign_old_owner":
            updates["version"] = 2
        document = cipher.encrypt(observation.model_copy(update=updates).model_dump_json())
    elif invalidity == "malformed":
        document = cipher.encrypt('{"version":2}')
    elif invalidity == "invalid_json":
        document = cipher.encrypt('{')
    elif invalidity == "nonobject":
        document = cipher.encrypt('[]')
    else:
        document = "tampered"
    await replace_document(runtime_case, document)
    assert await read_available(runtime_case.bundle, runtime_case.query) == ()
    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal inventory unavailable$"):
        await runtime_case.bundle.personal_tool_access.admit_discovery(runtime_case.query)
    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal inventory unavailable$"):
        await runtime_case.bundle.personal_tool_access.save_observation(command, lambda: command.query.now)
    assert (await observation_row(runtime_case)).document == document


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ("entry", "lookup", "decoding", "exit"))
async def test_failed_inventory_transaction_leaves_observation_and_events_unchanged(
    runtime_case: RuntimeCase,
    monkeypatch: pytest.MonkeyPatch,
    failure: Literal["entry", "lookup", "decoding", "exit"],
) -> None:
    await discovery(runtime_case, (approved_tool("initial"),)).discover(runtime_case.query)
    review = PersonalToolReview(connector_id="personal", namespace="trusted")
    catalogue = await runtime_case.bundle.personal_tool_administration.review(review)
    previous_row = await observation_row(runtime_case)
    previous_events = await events(runtime_case.database)
    original_session = runtime_case.database.session
    error = PersistenceOperationError("private storage failure")

    @asynccontextmanager
    async def failing_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        if failure == "entry":
            raise error
        async with original_session(mode=mode) as session:
            async def find_one(table: Table[RowT, KeyT], query: Query[RowT, ResultT]) -> ResultT | None:
                if table == PERSONAL_TOOL_OBSERVATION_TABLE:
                    if failure == "lookup":
                        raise error
                    if failure == "decoding":
                        raise PersistenceDecodingError(table.name, "document", ValueError("corrupt storage"))
                return await session.find_one(table, query)

            failing = Mock(spec=DatabaseSession, wraps=session)
            failing.find_one.side_effect = find_one
            yield failing
            if failure == "exit":
                raise error

    admission = await runtime_case.bundle.personal_tool_access.admit_discovery(runtime_case.query)
    access = runtime_case.bundle.personal_tool_access
    command = SavePersonalToolObservation(query=runtime_case.query, binding=admission.binding, expected_inventory_revision=admission.inventory_revision, tools=(approved_tool("replacement"),), expires_at=admission.binding.inventory_expires_at)
    with monkeypatch.context() as patch:
        patch.setattr(runtime_case.database, "session", failing_session)
        with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal inventory unavailable$") as failure_info:
            await access.save_observation(command, lambda: command.query.now)
    assert failure_info.value.__cause__ is None
    assert failure_info.value.__context__ is None
    assert await observation_row(runtime_case) == previous_row
    assert await events(runtime_case.database) == previous_events
    assert await runtime_case.bundle.personal_tool_administration.review(review) == catalogue


@pytest.mark.asyncio
async def test_private_inventory_dtos_are_frozen_and_revision_is_owner_specific(runtime_case: RuntimeCase) -> None:
    await discovery(runtime_case, (approved_tool("read"),)).discover(runtime_case.query)
    revision = (await runtime_case.bundle.personal_tool_access.admit_discovery(runtime_case.query)).inventory_revision
    assert isinstance(revision, PresentInventoryRevision)
    with pytest.raises((ValidationError, FrozenInstanceError)):
        revision.revision = "replacement"
