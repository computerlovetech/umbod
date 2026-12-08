import json
from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Literal

from tests.umbod.core.connectors.downstream_mcp.personal_discovery_audit import DiscoveryReadAudit, RowT, KeyT, ResultT
from umbod.core.persistence import PersistenceDecodingError, PersistenceOperationError, ReadSession, Table, TableIdentity
from umbod.core.connectors.downstream_mcp.personal.connections import SetPersonalConnectionEnabled

import pytest
from pydantic import ValidationError

from tests.umbod.core.connectors.downstream_mcp.personal_discovery_audit import AuditedDatabase, RestrictedCipher
from tests.umbod.core.connectors.downstream_mcp.personal_discovery_support import read_available
from tests.umbod.core.connectors.downstream_mcp.test_personal_runtime_authorizations import RuntimeCase, runtime_case
from tests.umbod.core.connectors.downstream_mcp.test_personal_tools_s3_contracts import approved_tool, replace_policy, save_matches
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.personal.connections.models import CanonicalPrincipal, PersonalConnectionKey
from umbod.core.connectors.downstream_mcp.personal.tools import PersonalRuntimeUnavailable, PersonalToolDiscoveryQuery
from umbod.core.connectors.downstream_mcp.stores.personal_discovery_schema import PERSONAL_DISCOVERY_IDENTITY, PERSONAL_DISCOVERY_TABLE
from umbod.core.connectors.downstream_mcp.stores.personal_runtime_authorizations import SavedOAuthPersonalBindingPolicy
from umbod.core.connectors.downstream_mcp.stores.personal_tool_discovery import PersonalToolDiscoveryStore
from umbod.core.connectors.downstream_mcp.stores.personal_tools_schema import PERSONAL_TOOL_OBSERVATION_IDENTITY, PERSONAL_TOOL_OBSERVATION_TABLE
from umbod.core.persistence import AllFields, Database, DeleteQuery, NoFilter, Query, TransactionMode, Unordered, UpsertCommand

__all__ = ["runtime_case"]


def saved_oauth_reader(database: Database) -> PersonalToolDiscoveryStore:
    cipher = AuthenticatedTextCipher("runtime-secret")
    return PersonalToolDiscoveryStore(database, cipher, SavedOAuthPersonalBindingPolicy(cipher))


async def discovery_query(case: RuntimeCase) -> PersonalToolDiscoveryQuery:
    return PersonalToolDiscoveryQuery(principal=case.query.key.principal, definitions=(await case.bundle.definitions.list()).definitions, now=case.query.now)


@pytest.mark.asyncio
@pytest.mark.parametrize("executable_only", [False, True])
async def test_discovery_reads_one_snapshot_and_never_reads_or_decrypts_credentials(runtime_case: RuntimeCase, executable_only: bool) -> None:
    policy = await replace_policy(runtime_case, (approved_tool("first"), approved_tool("second")))
    await save_matches(runtime_case, policy)
    permitted: set[str] = set()
    async with runtime_case.database.read_session() as session:
        for table in (PERSONAL_DISCOVERY_TABLE, PERSONAL_TOOL_OBSERVATION_TABLE):
            rows = await session.find_many(table, Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()))
            permitted.update(row.document for row in rows)
    database = AuditedDatabase(runtime_case.database, discovery_only=True)
    cipher = RestrictedCipher(AuthenticatedTextCipher("runtime-secret"), frozenset(permitted))
    reader = PersonalToolDiscoveryStore(database, cipher, SavedOAuthPersonalBindingPolicy(cipher))
    query = await discovery_query(runtime_case)
    selected = query.definitions + (query.definitions[0].model_copy(update={"connector_id": "another"}),)
    read = reader.read_available if executable_only else reader.read
    records = await read(query.model_copy(update={"definitions": selected}))
    assert tuple(record.tool.identity.downstream_name for record in records) == ("first", "second")
    assert database.read_sessions == 1
    assert database.write_sessions == 0
    assert database.audits[0].reads == 3
    assert cipher.decryptions == 2
    with pytest.raises(ValidationError):
        records[0].inventory_revision = "changed"


@pytest.mark.asyncio
@pytest.mark.parametrize("change,visible", [("display_name", True), ("tool_name_prefix", True), ("endpoint_url", False), ("foreign_owner", False), ("expired", True), ("future", False)])
async def test_discovery_checks_security_binding_not_display_metadata(runtime_case: RuntimeCase, change: str, visible: bool) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("read"),)))
    query = await discovery_query(runtime_case)
    definition = query.definitions[0]
    if change in ("display_name", "tool_name_prefix", "endpoint_url"):
        definition = definition.model_copy(update={change: "https://different.example/mcp" if change == "endpoint_url" else "Renamed"})
        query = query.model_copy(update={"definitions": (definition,)})
    elif change == "foreign_owner":
        query = query.model_copy(update={"principal": CanonicalPrincipal(namespace="trusted", subject="foreign")})
    else:
        query = query.model_copy(update={"now": query.now + (timedelta(hours=2) if change == "expired" else -timedelta(hours=2))})
    records = await runtime_case.bundle.personal_tool_discovery.read(query)
    assert bool(records) is visible
    if visible:
        assert records[0].definition == definition


@pytest.mark.asyncio
@pytest.mark.parametrize("table", [PERSONAL_DISCOVERY_TABLE, PERSONAL_TOOL_OBSERVATION_TABLE], ids=["availability", "observation"])
@pytest.mark.parametrize("invalidity", ["missing", "corrupt_ciphertext", "invalid_document", "foreign_owner"])
async def test_missing_corrupt_or_foreign_discovery_row_is_omitted(
    runtime_case: RuntimeCase,
    table: Table[RowT, KeyT],
    invalidity: str,
) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("read"),)))
    async with runtime_case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        if invalidity == "missing":
            await session.delete(table, DeleteQuery(NoFilter()))
        else:
            rows = await session.find_many(table, Query(filter=NoFilter(), projection=AllFields(), ordering=Unordered()))
            row = rows[0]
            cipher = AuthenticatedTextCipher("runtime-secret")
            if invalidity == "foreign_owner":
                value = json.loads(cipher.decrypt(row.model_dump()["document"]))
                value["key"] = PersonalConnectionKey(principal=CanonicalPrincipal(namespace="trusted", subject="foreign"), connector_id="personal").model_dump()
                document = cipher.encrypt(json.dumps(value))
            elif invalidity == "invalid_document":
                document = cipher.encrypt("{}")
            else:
                document = "corrupt"
            key = table.key_codec.model_type.model_validate(row.model_dump(exclude={"document"}))
            await session.upsert(table, UpsertCommand(key=key, row=row.model_copy(update={"document": document})))
    healthy_key = await second_connector(runtime_case)
    query = await discovery_query(runtime_case)
    reader = runtime_case.bundle.personal_tool_discovery
    for read in (reader.read, reader.read_available):
        assert [record.definition.connector_id for record in await read(query)] == [healthy_key.connector_id]


class FailingSnapshotReadAudit(DiscoveryReadAudit):
    def __init__(self, delegate: ReadSession, failed_table: TableIdentity | Literal["entry", "exit"], error: BaseException) -> None:
        super().__init__(delegate)
        self._failed_table = failed_table
        self._error = error

    async def find_one(self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]) -> ResultT | None:
        if self.reads >= 2 and table.identity == self._failed_table:
            raise self._error
        return await super().find_one(table, query)


class FailingSnapshotDatabase(AuditedDatabase):
    def __init__(self, case: RuntimeCase, failure: TableIdentity | Literal["entry", "exit"], error: BaseException) -> None:
        super().__init__(case.database, discovery_only=True)
        self._failure = failure
        self._error = error

    @asynccontextmanager
    async def read_session(self) -> AsyncIterator[ReadSession]:
        if self._failure == "entry":
            raise self._error
        async with self._delegate.read_session() as session:
            yield FailingSnapshotReadAudit(session, self._failure, self._error)
        if self._failure == "exit":
            raise self._error


@pytest.mark.asyncio
@pytest.mark.parametrize("executable_only", [False, True])
@pytest.mark.parametrize("failure", ["entry", PERSONAL_DISCOVERY_IDENTITY, PERSONAL_TOOL_OBSERVATION_IDENTITY, "exit"], ids=["entry", "availability", "observation", "exit"])
async def test_failed_snapshot_aborts_discovery_without_exposing_database_error(
    runtime_case: RuntimeCase,
    executable_only: bool,
    failure: TableIdentity | Literal["entry", "exit"],
) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("read"),)))
    await second_connector(runtime_case)
    database = FailingSnapshotDatabase(runtime_case, failure, PersistenceOperationError("private database failure sentinel"))
    reader = saved_oauth_reader(database)
    read = reader.read_available if executable_only else reader.read
    query = await discovery_query(runtime_case)
    with pytest.raises(PersonalRuntimeUnavailable, match=r"^Personal tools are temporarily unavailable$") as failure_info:
        await read(query)
    assert type(failure_info.value) is PersonalRuntimeUnavailable
    assert failure_info.value.__cause__ is None
    assert failure_info.value.__context__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("table", [PERSONAL_DISCOVERY_TABLE, PERSONAL_TOOL_OBSERVATION_TABLE], ids=["availability", "observation"])
async def test_undecodable_row_does_not_hide_healthy_connector(
    runtime_case: RuntimeCase, table: Table[RowT, KeyT],
) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("read"),)))
    await second_connector(runtime_case)
    failure = PersistenceDecodingError(table.name, "document", ValueError("corrupt row"))
    database = FailingSnapshotDatabase(runtime_case, table.identity, failure)
    reader = saved_oauth_reader(database)
    query = await discovery_query(runtime_case)
    for read in (reader.read, reader.read_available):
        assert [record.definition.connector_id for record in await read(query)] == [query.definitions[0].connector_id]


@pytest.mark.asyncio
async def test_cancelled_snapshot_read_propagates_cancellation(runtime_case: RuntimeCase) -> None:
    cancellation = CancelledError()
    reader = saved_oauth_reader(FailingSnapshotDatabase(runtime_case, "entry", cancellation))
    query = await discovery_query(runtime_case)
    with pytest.raises(CancelledError) as failure_info:
        await reader.read(query)
    assert failure_info.value is cancellation


@pytest.mark.asyncio
async def test_unexpected_discovery_query_error_is_not_translated(runtime_case: RuntimeCase) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("read"),)))
    await second_connector(runtime_case)
    error = RuntimeError("unexpected query error")
    database = FailingSnapshotDatabase(runtime_case, PERSONAL_DISCOVERY_IDENTITY, error)
    reader = saved_oauth_reader(database)
    with pytest.raises(RuntimeError) as failure_info:
        await reader.read(await discovery_query(runtime_case))
    assert failure_info.value is error


class InterleavedReadAudit(DiscoveryReadAudit):
    def __init__(self, delegate: ReadSession, mutate: Callable[[], Awaitable[None]]) -> None:
        super().__init__(delegate)
        self._mutate = mutate
        self.mutated = False

    async def find_one(self, table: Table[RowT, KeyT], query: Query[RowT, ResultT]) -> ResultT | None:
        result = await super().find_one(table, query)
        if table == PERSONAL_TOOL_OBSERVATION_TABLE and not self.mutated:
            self.mutated = True
            await self._mutate()
        return result


class InterleavedDatabase(AuditedDatabase):
    def __init__(self, case: RuntimeCase, mutate: Callable[[], Awaitable[None]]) -> None:
        super().__init__(case.database, discovery_only=True)
        self._mutate = mutate

    @asynccontextmanager
    async def read_session(self) -> AsyncIterator[ReadSession]:
        self.read_sessions += 1
        async with self._delegate.read_session() as session:
            audit = InterleavedReadAudit(session, self._mutate)
            self.audits.append(audit)
            yield audit


async def second_connector(case: RuntimeCase) -> PersonalConnectionKey:
    from umbod.core.connectors.downstream_mcp.stores import SaveConnectorDefinition
    from umbod.core.connectors.downstream_mcp.personal.connections import ReplacePersonalAuthorization
    from umbod.core.connectors.downstream_mcp.personal.oauth.grants.models import authorize_personal_grant
    from umbod.core.connectors.downstream_mcp.stores.personal_oauth_configurations import install_personal_oauth_configuration
    from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthSettings, PreconfiguredPublicOAuthClient
    from umbod.core.connectors.downstream_mcp.personal.tools import MissingInventoryRevision, SavePersonalToolObservation
    from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE, GroupConnectorPermissionKey, GroupConnectorPermissionRecord

    definition = (await case.bundle.definitions.list()).definitions[0].model_copy(update={"connector_id": "second", "public_path": "/mcp/proxies/second", "display_name": "Second", "tool_name_prefix": "Second"})
    await case.bundle.definitions.save(SaveConnectorDefinition(definition=definition))
    await case.bundle.publishing.publish_connector("second")
    async with case.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        configuration = await install_personal_oauth_configuration(session, AuthenticatedTextCipher("runtime-secret"), "second", PersonalOAuthSettings(requested_scopes=case.grant.requested_scopes, client=PreconfiguredPublicOAuthClient(issuer_url="https://issuer.example", client_id="client")))
        await session.upsert(CONNECTOR_PERMISSION_TABLE, UpsertCommand(key=GroupConnectorPermissionKey(group_id="team", connector_id="second"), row=GroupConnectorPermissionRecord(group_id="team", connector_id="second")))
    key = PersonalConnectionKey(principal=case.query.key.principal, connector_id="second")
    await case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=True))
    connection = await case.bundle.personal_connections.get(key)
    grant = case.grant.model_copy(update={"key": key, "configuration_revision": configuration.policy.revision})
    await case.bundle.personal_connections.replace_authorization(ReplacePersonalAuthorization(key=key, expected_revision=connection.revision, authorization=authorize_personal_grant(grant)))
    query = case.query.model_copy(update={"key": key})
    admission = await case.bundle.personal_tool_access.admit_discovery(query)
    tool = approved_tool("read")
    tool = tool.model_copy(update={"identity": tool.identity.model_copy(update={"connector_id": "second"})})
    await case.bundle.personal_tool_access.save_observation(SavePersonalToolObservation(query=query, binding=admission.binding, expected_inventory_revision=MissingInventoryRevision(kind="missing"), tools=(tool,), expires_at=admission.binding.inventory_expires_at), lambda: query.now)
    return key


@pytest.mark.asyncio
async def test_two_selected_connectors_share_snapshot_despite_interleaved_committed_disable(runtime_case: RuntimeCase) -> None:
    await save_matches(runtime_case, await replace_policy(runtime_case, (approved_tool("read"),)))
    key = await second_connector(runtime_case)

    async def disable_second() -> None:
        await runtime_case.bundle.personal_connections.set_enabled(SetPersonalConnectionEnabled(key=key, enabled=False))

    database = InterleavedDatabase(runtime_case, disable_second)
    reader = saved_oauth_reader(database)
    records = await reader.read(await discovery_query(runtime_case))
    assert {record.definition.connector_id for record in records} == {"personal", "second"}
    assert database.read_sessions == 1
    assert database.write_sessions == 0
    assert database.audits[0].reads == 4
    assert {record.definition.connector_id for record in await read_available(runtime_case.bundle, runtime_case.query)} == {"personal"}
