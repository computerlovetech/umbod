from asyncio import CancelledError
from collections.abc import AsyncIterator
from functools import partial
from typing import Never, cast

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from tests.support.provider_group_mappings import set_mappings
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.schema import GROUP_TABLE, GROUP_ID
from umbod.core.persistence import Database, DeleteQuery, Equals, TransactionMode
from umbod.core.system_settings import SettingsPermissionDenied, SettingsSource
from umbod.core.system_settings.provider_group_mappings import (
    EditProviderGroupMappings,
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    PreparedMappingReset,
    ProviderGroupMapping,
    ProviderGroupMappings,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsService,
    ResetProviderGroupMappings,
    SetProviderGroupMappings,
    UnregisteredMappingGroups,
    create_provider_group_mappings_service,
    prepare_mapping_reset_in_session,
    reset_prepared_mappings_in_session,
)

_ADMINISTRATOR = "administrator"
_RULE = ProviderGroupMapping(external_value="staff", group_id="team")
_SECOND = ProviderGroupMapping(external_value="staff", group_id="other")
_THIRD = ProviderGroupMapping(external_value=" Ståff ", group_id="team")


@pytest.mark.parametrize(
    ("revision", "error_type"),
    [
        pytest.param(None, "string_type", id="null"),
        pytest.param(42, "string_type", id="number"),
        pytest.param("a" * 63, "string_pattern_mismatch", id="short"),
        pytest.param("a" * 65, "string_pattern_mismatch", id="long"),
        pytest.param("A" * 64, "string_pattern_mismatch", id="uppercase"),
        pytest.param("g" * 64, "string_pattern_mismatch", id="non-hex"),
        pytest.param("a" * 64 + "\n", "string_pattern_mismatch", id="trailing-newline"),
    ],
)
def test_set_mappings_rejects_malformed_revision(revision: object, error_type: str) -> None:
    with pytest.raises(ValidationError) as caught:
        SetProviderGroupMappings.model_validate({"operation": "set", "expected_revision": revision, "mappings": []})
    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [(("expected_revision",), error_type)]


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        groups = create_group_management(runtime.database)
        for group_id in ("team", "other"):
            await groups.register_group(RegisterGroup(group_id=group_id))
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def service(database: Database) -> ProviderGroupMappingsService:
    return create_provider_group_mappings_service(database)


@pytest.mark.asyncio
@pytest.mark.parametrize("mappings", [(), (_RULE,)])
async def test_save_and_idempotent_reset(
    service: ProviderGroupMappingsService, database: Database, mappings: ProviderGroupMappings
) -> None:
    initial = await service.get(_ADMINISTRATOR)
    assert initial.mappings == ()
    assert initial.source is SettingsSource.BUILT_IN_DEFAULT

    saved = await set_mappings(service, mappings)
    assert saved.mappings == mappings
    assert saved.source is SettingsSource.ADMIN_OVERRIDE
    assert saved.revision != initial.revision
    assert await service.get(_ADMINISTRATOR) == saved
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        target = await prepare_mapping_reset_in_session(session, saved.revision)
        assert isinstance(target, PreparedMappingReset) and target.override == saved
        assert await reset_prepared_mappings_in_session(session, target) == initial
        assert await prepare_mapping_reset_in_session(session, saved.revision) == ProviderGroupMappingsRevisionConflict()
        assert await prepare_mapping_reset_in_session(session, initial.revision) == initial
    assert await service.get(_ADMINISTRATOR) == initial


@pytest.mark.asyncio
async def test_reviewed_reset_cannot_delete_reordered_or_restored_mappings(
    service: ProviderGroupMappingsService, database: Database,
) -> None:
    saved = await set_mappings(service, (_RULE, _THIRD))
    async with database.read_session() as session:
        target = await prepare_mapping_reset_in_session(session, saved.revision)
        assert isinstance(target, PreparedMappingReset)
    reordered = await set_mappings(service, (_THIRD, _RULE))
    assert reordered.revision != saved.revision
    async with database.read_session() as session:
        assert await prepare_mapping_reset_in_session(session, saved.revision) == ProviderGroupMappingsRevisionConflict()
    assert await set_mappings(service, saved.mappings) == saved
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await reset_prepared_mappings_in_session(session, target) == ProviderGroupMappingsRevisionConflict()
    assert await service.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
async def test_edit_preserves_survivors_and_appends_exact_pairs_in_order(service: ProviderGroupMappingsService) -> None:
    saved = await set_mappings(service, (_THIRD, _SECOND, _RULE))
    new = ProviderGroupMapping(external_value="STAFF", group_id="team")
    another = ProviderGroupMapping(external_value=" Ståff ", group_id="other")
    edit = EditProviderGroupMappings(
        operation="edit", expected_revision=saved.revision, remove=(_SECOND,), add=(new, another)
    )
    result = await service.update(_ADMINISTRATOR, edit)
    assert isinstance(result, EffectiveProviderGroupMappings)
    assert result.mappings == (_THIRD, _RULE, new, another)
    assert result == await service.get(_ADMINISTRATOR)


@pytest.mark.asyncio
async def test_set_rejects_all_unregistered_groups_without_saving_valid_prefix(
    service: ProviderGroupMappingsService,
) -> None:
    saved = await set_mappings(service, (_RULE,))
    mappings = (
        _SECOND,
        ProviderGroupMapping(external_value="staff", group_id="missing"),
        ProviderGroupMapping(external_value="staff", group_id="unknown"),
    )
    change = SetProviderGroupMappings(operation="set", expected_revision=saved.revision, mappings=mappings)
    assert await service.update(_ADMINISTRATOR, change) == UnregisteredMappingGroups((1, 2), "mappings")
    assert await service.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("add", "remove", "expected"),
    [
        pytest.param(
            (_SECOND, ProviderGroupMapping(external_value="staff", group_id="missing")), (),
            UnregisteredMappingGroups((1,), "add"), id="add-unregistered",
        ),
        pytest.param(
            (_SECOND, _RULE), (), InvalidProviderGroupMappingsEdit("add", (1,), "already_mapped"), id="add-existing",
        ),
        pytest.param(
            (), (_RULE, _SECOND), InvalidProviderGroupMappingsEdit("remove", (1,), "not_mapped"), id="remove-absent",
        ),
    ],
)
async def test_invalid_edit_reports_original_index_without_applying_valid_prefix(
    service: ProviderGroupMappingsService,
    add: ProviderGroupMappings,
    remove: ProviderGroupMappings,
    expected: UnregisteredMappingGroups | InvalidProviderGroupMappingsEdit,
) -> None:
    saved = await set_mappings(service, (_RULE, _THIRD))
    edit = EditProviderGroupMappings(operation="edit", expected_revision=saved.revision, add=add, remove=remove)
    assert await service.update(_ADMINISTRATOR, edit) == expected
    assert await service.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
async def test_stale_revision_precedes_identical_set_and_edit_validation(service: ProviderGroupMappingsService) -> None:
    initial = await service.get(_ADMINISTRATOR)
    saved = await set_mappings(service, (_RULE,))
    identical = SetProviderGroupMappings(operation="set", expected_revision=initial.revision, mappings=saved.mappings)
    invalid = EditProviderGroupMappings(operation="edit", expected_revision=initial.revision, add=(_RULE,))
    for change in (identical, invalid):
        assert await service.update(_ADMINISTRATOR, change) == ProviderGroupMappingsRevisionConflict()
        assert await service.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
async def test_removing_last_pair_saves_empty_override(service: ProviderGroupMappingsService) -> None:
    saved = await set_mappings(service, (_RULE,))
    edit = EditProviderGroupMappings(operation="edit", expected_revision=saved.revision, remove=(_RULE,))
    result = await service.update(_ADMINISTRATOR, edit)
    assert isinstance(result, EffectiveProviderGroupMappings)
    assert result.mappings == ()
    assert result.source is SettingsSource.ADMIN_OVERRIDE
    assert await service.get(_ADMINISTRATOR) == result


@pytest.mark.asyncio
async def test_unregistered_survivor_identified_by_original_index(
    service: ProviderGroupMappingsService, database: Database
) -> None:
    saved = await set_mappings(service, (_RULE, _SECOND))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.delete(GROUP_TABLE, DeleteQuery(Equals(GROUP_ID, "other")))
    edit = EditProviderGroupMappings(
        operation="edit", expected_revision=saved.revision, remove=(_RULE,), add=(_THIRD,)
    )
    assert await service.update(_ADMINISTRATOR, edit) == UnregisteredMappingGroups(indexes=(1,), field="mappings")
    assert await service.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
async def test_only_administrators_can_review_or_change_mappings(service: ProviderGroupMappingsService) -> None:
    saved = await set_mappings(service, (_RULE,))
    reset = ResetProviderGroupMappings(operation="reset", expected_revision=saved.revision)
    with pytest.raises(SettingsPermissionDenied):
        await service.get("member")
    with pytest.raises(SettingsPermissionDenied):
        await service.update(
            "member", SetProviderGroupMappings(operation="set", expected_revision=saved.revision, mappings=())
        )
    with pytest.raises(TypeError):
        await service.update(_ADMINISTRATOR, cast(ProviderGroupMappingsChange, reset))
    assert await service.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["get", "set"])
@pytest.mark.parametrize("failure_type", [OSError, CancelledError])
async def test_storage_boundary_propagates_unexpected_failures_and_cancellation(
    operation: str,
    failure_type: type[BaseException],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = create_inmemory_runtime()
    service = create_provider_group_mappings_service(runtime.database)
    invoke = {
        "get": partial(service.get, _ADMINISTRATOR),
        "set": partial(service.update, _ADMINISTRATOR, SetProviderGroupMappings(
            operation="set", expected_revision="a" * 64, mappings=()
        )),
    }[operation]
    failure = failure_type("injected failure")

    def fail_read() -> Never:
        raise failure

    def fail_write(*, mode: TransactionMode) -> Never:
        raise failure

    monkeypatch.setattr(runtime.database, "read_session", fail_read)
    monkeypatch.setattr(runtime.database, "session", fail_write)

    with pytest.raises(failure_type) as raised:
        await invoke()
    assert raised.value is failure
