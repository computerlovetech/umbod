from collections.abc import AsyncIterator
from typing import cast

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.groups import delete_group
from umbod.config import AppConfig
from umbod.config.app import McpConfig, OidcConfig
from umbod.config.group_membership import ConfiguredGroupMembershipSource
from umbod.core.callers.membership import UNAVAILABLE_GROUP_MEMBERSHIP, GroupMembershipResolver
from umbod.core.groups import GroupDeletionCheckUnavailable, RegisterGroup, RegisterGroupMetadata
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.persistence import (
    Database,
    Field,
    IntegerCodec,
    PersistenceDecodingError,
    JsonValueCodec,
    KeyCodec,
    RowCodec,
    Table,
    TransactionMode,
    UpsertCommand,
)
from umbod.core.system_settings import SettingsStorageUnavailable
from tests.support.provider_group_mappings import reset_mappings, set_mappings
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    PreparedMappingReset,
    create_provider_group_mappings_service,
    prepare_mapping_reset_in_session,
    reset_prepared_mappings_in_session,
)
from umbod.core.system_settings.provider_group_mappings.schema import (
    MAPPINGS_IDENTITY,
    ProviderGroupMappingsKey,
)

_ADMINISTRATOR = "administrator"
_ISSUER = "https://identity.example.test/"
_RULE = ProviderGroupMapping(external_value="staff", group_id="team")
_OVERRIDE = ProviderGroupMapping(external_value="staff", group_id="another-team")


class _RawRow(ProviderGroupMappingsKey):
    settings: object


_KEY = Field[_RawRow, int](MAPPINGS_IDENTITY, "singleton", IntegerCodec())
_VALUE = Field[_RawRow, object](MAPPINGS_IDENTITY, "settings", JsonValueCodec())
_RAW_TABLE = Table(
    MAPPINGS_IDENTITY,
    RowCodec(_RawRow, (cast(Field[_RawRow, object], _KEY), _VALUE)),
    KeyCodec(ProviderGroupMappingsKey, (cast(Field[_RawRow, object], _KEY),)),
)


async def _write_raw_row(database: Database, payload: object) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(
            _RAW_TABLE,
            UpsertCommand(
                key=ProviderGroupMappingsKey(singleton=1),
                row=_RawRow(singleton=1, settings=payload),
            ),
        )


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


def _oidc_config(claim: str = "groups") -> AppConfig:
    return AppConfig(
        oidc=OidcConfig(issuer_url=_ISSUER),
        mcp=McpConfig(auth_mode="oidc", permission_group_claim=claim),
    )


def _resolved_groups(resolver: GroupMembershipResolver) -> frozenset[str]:
    return frozenset(
        resolver.resolve_verified(
            {"iss": _ISSUER, "groups": ["staff", "unmatched", "team"], "roles": ["team"]},
        ).group_ids
    )


@pytest.mark.asyncio
async def test_captures_only_saved_rules_until_reset(database: Database) -> None:
    groups = create_group_management(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    await groups.register_group(RegisterGroup(group_id="another-team"))
    config = _oidc_config()
    source = ConfiguredGroupMembershipSource(config, database)
    admin = create_provider_group_mappings_service(database)
    before_save = await source.capture()
    assert _resolved_groups(before_save) == set()

    saved = await set_mappings(admin, (_OVERRIDE,))
    assert (await admin.get(_ADMINISTRATOR)).mappings == (_OVERRIDE,)
    assert _resolved_groups(await source.capture()) == {"another-team"}
    assert _resolved_groups(before_save) == set()

    await reset_mappings(database, saved)
    assert _resolved_groups(await source.capture()) == set()


@pytest.mark.asyncio
async def test_reads_configured_labels_only_for_requested_groups(database: Database) -> None:
    groups = create_group_management(database)
    await groups.register_group_metadata(
        RegisterGroupMetadata(group_id="team", label="Team workspace", description="")
    )
    await groups.register_group(RegisterGroup(group_id="other"))
    source = ConfiguredGroupMembershipSource(_oidc_config(), database)

    assert await source.labels(("team", "missing")) == {"team": "Team workspace"}


@pytest.mark.asyncio
async def test_missing_mapping_target_does_not_grant_membership(database: Database) -> None:
    source = ConfiguredGroupMembershipSource(_oidc_config(), database)
    await _write_raw_row(database, [_RULE.model_dump()])

    assert _resolved_groups(await source.capture()) == set()


@pytest.mark.asyncio
async def test_missing_mapping_target_preserves_other_targets_for_same_value(database: Database) -> None:
    await create_group_management(database).register_group(RegisterGroup(group_id="other"))
    source = ConfiguredGroupMembershipSource(_oidc_config(), database)
    other_rule = ProviderGroupMapping(external_value="staff", group_id="other")
    await _write_raw_row(database, [_RULE.model_dump(), other_rule.model_dump()])

    assert _resolved_groups(await source.capture()) == {"other"}


@pytest.mark.asyncio
async def test_legacy_mappings_with_missing_target_can_be_reviewed_and_reset(database: Database) -> None:
    await _write_raw_row(database, [_RULE.model_dump()])
    admin = create_provider_group_mappings_service(database)
    saved = await admin.get(_ADMINISTRATOR)
    assert saved.mappings == (_RULE,)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        target = await prepare_mapping_reset_in_session(session, saved.revision)
        assert target == PreparedMappingReset(override=saved, generation="legacy")
        result = await reset_prepared_mappings_in_session(session, target)
    assert result == await admin.get(_ADMINISTRATOR)
    assert result.mappings == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"mappings": []},
        {"generation": "legacy", "mappings": []},
        {"generation": "00000000-0000-1000-8000-000000000001", "mappings": []},
        {"generation": "00000000-0000-4000-8000-000000000001", "mappings": [], "extra": True},
        {"mappings": [{**_RULE.model_dump(), "issuer": _ISSUER, "claim": "groups"}], "published": False},
        [{**_RULE.model_dump(), "group_id": None}],
        [{**_RULE.model_dump(), "claim": "groups"}],
        [_RULE.model_dump(), _RULE.model_dump()],
    ],
)
async def test_unreadable_saved_rules_fail_closed_even_on_reset(
    database: Database, payload: object,
) -> None:
    groups = create_group_management(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    admin = create_provider_group_mappings_service(database)
    initial = await admin.get(_ADMINISTRATOR)
    await _write_raw_row(database, payload)
    config = _oidc_config()
    source = ConfiguredGroupMembershipSource(config, database)

    assert await source.capture() is UNAVAILABLE_GROUP_MEMBERSHIP
    assert await delete_group(database, "team") == GroupDeletionCheckUnavailable()
    assert tuple(group.group_id for group in await groups.list_groups()) == ("team",)
    with pytest.raises(SettingsStorageUnavailable):
        await admin.get(_ADMINISTRATOR)
    async with database.read_session() as session:
        with pytest.raises(PersistenceDecodingError):
            await prepare_mapping_reset_in_session(session, initial.revision)
    assert await source.capture() is UNAVAILABLE_GROUP_MEMBERSHIP
