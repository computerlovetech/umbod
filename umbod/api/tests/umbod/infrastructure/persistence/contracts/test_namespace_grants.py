import asyncio
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.filesystem.managed_grants import (
    ACCESS as _ACCESS, ADMIN as _ADMIN, ISSUER as _ISSUER, issue_target as _agent, shared_namespace as _namespace,
)
from tests.umbod.core.filesystem.test_database_persistence import FailingCommitDatabase
from umbod.core.administrator.action_reviews import NamespaceReview, ReviewActor, ReviewDecision, create_action_reviews
from umbod.core.filesystem.target_grants import (
    FilesystemGrantConflict, FilesystemGrantManagementService, FilesystemGrantSnapshot, NamespaceAssignment,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.infrastructure.persistence.schema_preparation import prepare_application_schema


@pytest.mark.asyncio
async def test_review_fences_staged_action_change_and_prunes_only_deleted_namespace(database: Database) -> None:
    await prepare_application_schema(database)
    target = await _agent(database)
    view = await _namespace(database, "Team")
    retained = await _namespace(database, "Retained")
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    current = await service.read(_ADMIN, target)
    keep = NamespaceAssignment(namespace_id=retained.id, access="read_write")
    staged = await service.replace(
        _ADMIN, target, expected_etag=current.etag, enabled=False, node_shares_enabled=True,
        direct=(keep, NamespaceAssignment(namespace_id=view.id, access="read")),
    )
    reviews = create_action_reviews(database, namespace_issuer=_ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    actor = ReviewActor("admin", "identity")
    pending = await reviews.prepare_workspace_namespace(view.id, view.revision, view.root_revision, actor)
    assert isinstance(pending, NamespaceReview) and target.target_id not in pending.model_dump_json()
    await service.replace(
        _ADMIN, target, expected_etag=staged.etag, enabled=True, node_shares_enabled=True,
        direct=(keep, NamespaceAssignment(namespace_id=view.id, access="read_write")),
    )
    stale = await reviews.decide_gui(pending.interaction_id, actor, ReviewDecision.APPROVE, operation="delete_namespace")
    assert isinstance(stale, NamespaceReview) and stale.status == "stale"
    fresh = await reviews.prepare_workspace_namespace(view.id, view.revision, view.root_revision, actor)
    assert isinstance(fresh, NamespaceReview)
    result = await reviews.decide_gui(fresh.interaction_id, actor, ReviewDecision.APPROVE, operation="delete_namespace")
    assert isinstance(result, NamespaceReview) and result.status == "completed"
    remaining = await service.read(_ADMIN, target)
    assert remaining.enabled
    assert [(row.namespace_id, row.direct) for row in remaining.namespaces] == [(retained.id, "read_write")]


@pytest.mark.asyncio
async def test_serialized_replacement_rejects_loser_and_rolls_back_gate_with_direct(database: Database) -> None:
    await prepare_application_schema(database)
    target = await _agent(database)
    view = await _namespace(database, "Team")
    service = FilesystemGrantManagementService(database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    current = await service.read(_ADMIN, target)
    broken = FilesystemGrantManagementService(FailingCommitDatabase(database, False), _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
    direct = (NamespaceAssignment(namespace_id=view.id, access="read"),)
    with pytest.raises(RuntimeError, match="injected transaction failure"):
        await broken.replace(
            _ADMIN, target, expected_etag=current.etag,
            enabled=True, node_shares_enabled=True, direct=direct,
        )
    assert await service.read(_ADMIN, target) == current
    results = await asyncio.gather(*(
        service.replace(
            _ADMIN, target, expected_etag=current.etag,
            enabled=enabled, node_shares_enabled=True, direct=direct,
        )
        for enabled in (False, True)
    ), return_exceptions=True)
    assert sum(isinstance(result, FilesystemGrantConflict) for result in results) == 1
    winner, = (result for result in results if isinstance(result, FilesystemGrantSnapshot))
    assert await service.read(_ADMIN, target) == winner


@pytest.mark.asyncio
async def test_sqlite_reopens_committed_grants_and_gate(tmp_path: Path) -> None:
    path = tmp_path / "grants.sqlite3"
    runtime = await prepared_sqlite_runtime(path)
    try:
        target = await _agent(runtime.database)
        view = await _namespace(runtime.database, "Team")
        service = FilesystemGrantManagementService(runtime.database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
        current = await service.read(_ADMIN, target)
        saved = await service.replace(
            _ADMIN, target, expected_etag=current.etag, enabled=True, node_shares_enabled=True,
            direct=(NamespaceAssignment(namespace_id=view.id, access="read_write"),),
        )
    finally:
        await runtime.shutdown()
    reopened = await prepared_sqlite_runtime(path)
    try:
        reader = FilesystemGrantManagementService(reopened.database, _ACCESS, _ISSUER, registry=DEFAULT_TARGET_REGISTRY)
        assert await reader.read(_ADMIN, target) == saved
    finally:
        await reopened.shutdown()
