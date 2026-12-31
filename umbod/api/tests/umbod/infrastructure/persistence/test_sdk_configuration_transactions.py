from asyncio import Event, TaskGroup, timeout
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import SecretStr

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.connector_permissions import register_group_with_grants
from tests.support.sdk_configuration import allow_commit, put_binding, save_settings
from tests.support.sdk_revision_application import AUTHOR, CANDIDATE_SOURCE, SAVED_VALUES, RevisionApplyScenario, RevisionTestRuntime
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.administrator.action_reviews import BindingBatchReview, ReviewActor, create_action_reviews
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed.binding_batch import BindingBatch, BindingBatchService
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration, create_target_readiness
from umbod.core.connectors.sdk.managed.http_authentication import (
    BearerSdkHttp, SdkHttpAuthenticationKey, SdkHttpAuthenticationSnapshot,
)
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.runtime_projection import (
    DatabaseSdkProjection, SdkAdmission, read_sdk_admission,
)
from umbod.core.connectors.sdk.setup import (
    HttpTargetProposal, NeedsAttention, PrepareSetup, Ready, SetupFailure, WaitingForUser, create_sdk_setup, http_approvals, utc_now,
)
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import Database, DatabaseSession, PersistenceOperationError, TransactionMode
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema


type OpenDatabase = Callable[[], AbstractAsyncContextManager[Database]]
type Flow = Literal["workspace", "setup"]
type Origin = Literal["installed", "authored"]
_ACTOR = ReviewActor("admin", "identity")
_TARGETS = {"tracker": "Read issues", "audit": "Read audit events"}


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def open_database(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[OpenDatabase]:
    @asynccontextmanager
    async def sqlite() -> AsyncIterator[Database]:
        runtime = await prepared_sqlite_runtime(tmp_path / "reviews.sqlite")
        try:
            yield runtime.database
        finally:
            await runtime.shutdown()

    if request.param == "sqlite":
        yield sqlite
    else:
        async with postgresql_namespace() as namespace:
            async with namespace.open_database() as database:
                await migrate_postgresql_schema(database, namespace.schema)
            yield namespace.open_database


class _Reader:
    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: CANDIDATE_SOURCE}


def _scenario(database: Database) -> RevisionApplyScenario:
    runtime = RevisionTestRuntime()
    manifest = runtime.manifests[CANDIDATE_SOURCE]
    runtime.manifests[CANDIDATE_SOURCE] = manifest.model_copy(update={"http_targets": _TARGETS})
    return RevisionApplyScenario(database, runtime)


def _credential(label: str) -> BearerSdkHttp:
    return BearerSdkHttp(
        origin="https://tracker.example", authentication_type="bearer", bearer_token=SecretStr("private-" + label),
    )


async def _publish(scenario: RevisionApplyScenario, origin: Origin) -> UUID:
    database = scenario.database
    if origin == "installed":
        package = InstalledPackage("example-tools", "/data/example_tools-1.dist-info", ("greeter",))
        result = await reconcile_installed(database, InstalledSelection(1, (package,)), scenario.runtime, _Reader())
        assert result is ReconcileResult.APPLIED
        connector, = await scenario.catalog.list_connectors()
        connector_id = connector.connector_id
    else:
        draft = await scenario.drafts.create(AUTHOR, CANDIDATE_SOURCE)
        receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
        assert isinstance(receipt, ManagedConnectorReceipt)
        connector_id = receipt.connector_id
    await save_settings(database, connector_id, SAVED_VALUES)
    revision = await scenario.catalog.read_active_revision_id(connector_id)
    for name in _TARGETS:
        await put_binding(database, scenario.http, SdkHttpAuthenticationKey(connector_id, revision, name), _credential(name))
    identity = sdk_permission_id(connector_id)
    await (await create_connector_publishing_store(database)).publish_connector(identity)
    activation = await create_capability_activation_store(database)
    await activation.set_status(CapabilityRef("sdk", identity, "tool", "greet"), ActivationStatus.ENABLED)
    await register_group_with_grants(database, "members", (), (ConnectorCapabilityRef(identity, "tool", "greet"),))
    policy = ConnectorInvocationPolicyKey("sdk", identity, "greet")
    await DatabaseConnectorInvocationPolicyStore(database).compare_and_set_batch((ConnectorInvocationPolicyUpdate(policy, "ask", 0),))
    return connector_id


@dataclass(frozen=True)
class _Live:
    admission: SdkAdmission
    bindings: SdkHttpAuthenticationSnapshot
    publication_revision: int
    revision: str


async def _observe(scenario: RevisionApplyScenario, connector_id: UUID, label: str) -> _Live:
    database = scenario.database
    targets = create_target_readiness(database, scenario.http)
    configuration = await scenario.catalog.read_with_targets(connector_id, targets)
    assert configuration.published
    tool, = await DatabaseSdkProjection(database, targets).read_capabilities()
    assert tool.connector_id == connector_id and tool.capability.key == "greet"
    identity = sdk_permission_id(connector_id)
    grants = await create_group_permission_store(database)
    assert (await grants.list_group_permissions("members")).capabilities == (ConnectorCapabilityRef(identity, "tool", "greet"),)
    assert not (await grants.list_group_permissions("ungranted")).capabilities
    policy = await DatabaseConnectorInvocationPolicyStore(database).get(ConnectorInvocationPolicyKey("sdk", identity, "greet"))
    assert policy and policy.mode == "ask" and policy.revision == 1
    async with database.read_session() as session:
        admission = await read_sdk_admission(session, connector_id, "tool", "greet")
        bindings = await scenario.http.read_in_session(session, connector_id)
    assert isinstance(admission, SdkAdmission)
    assert admission.pin == bindings.pin and bindings.ready
    assert admission.configuration.values == {"workspace": label}
    assert str(admission.configuration.generation) == configuration.settings.generation
    for target, credential in (("tracker", "tracker" if label == "unchanged" else label), ("audit", "audit")):
        key = SdkHttpAuthenticationKey(connector_id, bindings.active_revision_id, target)
        token = await scenario.http.bearer_token_for(key, bindings.configured[target].version)
        assert token == _credential(credential).bearer_token
    snapshot = await scenario.store.read_snapshot(connector_id)
    return _Live(admission, bindings, snapshot.publication_revision, configuration.settings.revision)


@dataclass(frozen=True)
class _Reviews:
    batch: BindingBatch
    interaction_id: UUID
    setup_id: UUID
    idempotency_key: UUID


def _service(scenario: RevisionApplyScenario) -> BindingBatchService:
    return BindingBatchService(scenario.http, "approval-key", create_target_readiness(scenario.database, scenario.http))


async def _prepare(scenario: RevisionApplyScenario, connector: UUID, before: _Live) -> _Reviews:
    revision = before.bindings.active_revision_id
    command = BindingBatch(
        connector, revision, before.revision, {"workspace": "workspace"}, {"tracker": _credential("workspace")},
        {"tracker": before.bindings.configured["tracker"].version},
        frozenset({"expected_active_revision_id", "expected_revision", "configuration", "http_targets", "expected_http_versions"}),
    )
    pending = await create_action_reviews(scenario.database, registry=DEFAULT_TARGET_REGISTRY).prepare_binding_batch(command, _ACTOR, _service(scenario))
    setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
    proposal = HttpTargetProposal("tracker", _credential("setup").origin, "bearer", "replace")
    key = uuid4()
    review = await setup.prepare(PrepareSetup(connector, revision, (proposal,), key, {"workspace": "setup"}))
    assert isinstance(review, WaitingForUser) and review.published
    return _Reviews(command, pending.interaction_id, review.setup_id, key)


async def _approve(scenario: RevisionApplyScenario, reviews: _Reviews, flow: Flow) -> None:
    administration = await create_managed_sdk_administration(
        scenario.database, scenario.runtime, scenario.http, supported_deployment=True,
    )
    if flow == "setup":
        setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
        result = await setup.approve(
            reviews.setup_id, http_approvals({"tracker": _credential(flow)}), {"workspace": flow},
            administration.check_settings, guard=allow_commit,
        )
        assert isinstance(result, Ready | NeedsAttention)
    else:
        decision = await create_action_reviews(scenario.database, registry=DEFAULT_TARGET_REGISTRY).approve_binding_batch(
            reviews.interaction_id, _ACTOR, reviews.batch, _service(scenario), administration.check_settings, guard=allow_commit,
        )
        assert isinstance(decision, BindingBatchReview)


async def _assert_outcome(scenario: RevisionApplyScenario, reviews: _Reviews, winner: Flow, checkpoint: int) -> None:
    decision = await create_action_reviews(scenario.database, registry=DEFAULT_TARGET_REGISTRY).inspect_binding_batch(reviews.interaction_id, _ACTOR)
    setup = create_sdk_setup(scenario.database, scenario.http, clock=utc_now)
    receipt = await setup.receipt_by_id(reviews.setup_id)
    assert decision
    if winner == "setup":
        assert isinstance(receipt, Ready) and receipt.published
        assert decision.status == "stale" and decision.receipt is None
    else:
        assert decision.status == "completed" and decision.receipt
        assert isinstance(receipt, NeedsAttention)
    change, = await DatabaseEventStream(scenario.database).list_after(checkpoint, 20)
    assert change.event.event_type == "connector.discovery.changed"
    assert change.event.metadata == {
        "connector_kind": "sdk", "connector_id": sdk_permission_id(reviews.batch.connector_id),
        "http_provider.tracker": "bearer",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["installed", "authored"])
@pytest.mark.parametrize("winner", ["workspace", "setup"])
async def test_competing_live_reviews_install_one_durable_generation(
    open_database: OpenDatabase, origin: Origin, winner: Flow,
) -> None:
    entered, release = Event(), Event()

    async def pause() -> None:
        entered.set()
        await release.wait()

    async with open_database() as writer, open_database() as reader:
        delayed, current = _scenario(writer), _scenario(reader)
        connector = await _publish(delayed, origin)
        before = await _observe(current, connector, "unchanged")
        reviews = await _prepare(delayed, connector, before)
        checkpoint = (await DatabaseEventStream(reader).list_after(0, 100))[-1].sequence
        delayed.runtime.after_check = pause
        loser = "setup" if winner == "workspace" else "workspace"
        async with timeout(10), TaskGroup() as tasks:
            tasks.create_task(_approve(delayed, reviews, loser))
            await entered.wait()
            assert await _observe(current, connector, "unchanged") == before
            await _approve(current, reviews, winner)
            after = await _observe(current, connector, winner)
            release.set()
        assert delayed.runtime.checked == [{"workspace": loser}]
        assert current.runtime.checked == [{"workspace": winner}]
        assert before.admission.pin == after.admission.pin
        assert before.publication_revision == after.publication_revision
        assert before.admission.configuration.generation != after.admission.configuration.generation
        assert before.revision != after.revision
        assert before.bindings.configured["tracker"].version != after.bindings.configured["tracker"].version
        assert before.bindings.configured["audit"] == after.bindings.configured["audit"]
        await _assert_outcome(current, reviews, winner, checkpoint)

    async with open_database() as reopened:
        restored = _scenario(reopened)
        assert await _observe(restored, connector, winner) == after
        await _assert_outcome(restored, reviews, winner, checkpoint)


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_uncertain_setup_commit_recovers_only_the_durable_generation(
    open_database: OpenDatabase, monkeypatch: pytest.MonkeyPatch, committed: bool,
) -> None:
    async with open_database() as writer:
        scenario = _scenario(writer)
        connector = await _publish(scenario, "authored")
        before = await _observe(scenario, connector, "unchanged")
        reviews = await _prepare(scenario, connector, before)
        checkpoint = (await DatabaseEventStream(writer).list_after(0, 100))[-1].sequence
        administration = await create_managed_sdk_administration(
            writer, scenario.runtime, scenario.http, supported_deployment=True,
        )
        setup = create_sdk_setup(writer, scenario.http, clock=utc_now)
        transaction = writer.session

        @asynccontextmanager
        async def fault(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
            async with transaction(mode=mode) as session:
                yield session
                if not committed:
                    raise PersistenceOperationError("commit failed")
            raise PersistenceOperationError("response lost")

        with monkeypatch.context() as patch:
            patch.setattr(writer, "session", fault)
            result = await setup.approve(
                reviews.setup_id, http_approvals({"tracker": _credential("setup")}), {"workspace": "setup"},
                administration.check_settings, guard=allow_commit,
            )
        assert result == SetupFailure("write_unconfirmed")
        assert scenario.runtime.checked == [{"workspace": "setup"}]

    async with open_database() as reopened:
        current = _scenario(reopened)
        recovered = await create_sdk_setup(reopened, current.http, clock=utc_now).status_by_key(reviews.idempotency_key)
        events = await DatabaseEventStream(reopened).list_after(checkpoint, 20)
        if committed:
            assert isinstance(recovered, Ready) and recovered.published
            after = await _observe(current, connector, "setup")
            assert before.admission.configuration.generation != after.admission.configuration.generation
            assert len(events) == 1
        else:
            assert isinstance(recovered, WaitingForUser)
            assert await _observe(current, connector, "unchanged") == before
            assert not events
