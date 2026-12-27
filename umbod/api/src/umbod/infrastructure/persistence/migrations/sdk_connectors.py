from collections import Counter
from typing import Any, Protocol

from umbod.core.persistence.runtime import PersistenceStartupError

from .sdk_records import scoped_id, upgrade_review, upgrade_settings


SDK_TABLES = {
    "portable_" + suffix: "sdk_" + suffix
    for suffix in (
        "connector_drafts", "connector_revisions", "connector_shared_drafts",
        "connector_revision_actors", "connector_revision_validations", "configuration_generations",
        "http_binding_generations", "managed_active_revisions", "managed_configuration_rejections",
        "managed_connectors", "managed_submission_actors", "managed_capability_descriptions",
        "managed_configurations", "managed_http_targets", "managed_http_authentication",
        "managed_readiness", "managed_tool_catalogs", "http_setups", "installed_fence", "installed_connectors",
    )
}
DESCRIPTIONS = "connector_capability_description_overrides"
_SHARED = (
    "connector_publication_states", "mcp_group_capability_permissions", "mcp_group_connector_permissions",
)
_TAGGED = ("capability_activation_states", "connector_invocation_policies", DESCRIPTIONS)
_OTHER = ("downstream_mcp_connector_definitions", "connector_configurations", "connector_configuration_generations")
_REVIEWS = "administrator_action_reviews"


class UpgradeSession(Protocol):
    async def query(self, table: str, statement: str, *parameters: object) -> list[dict[str, Any]]: ...

    async def replace_description_constraint(self) -> None: ...


async def _scoped_rows(session: UpgradeSession, table: str) -> list[dict[str, Any]]:
    condition = "substr(connector_id, 1, 9) = 'portable:' OR substr(connector_id, 1, 4) = 'sdk:'"
    if table in _TAGGED:
        condition += " OR connector_kind IN ('portable', 'sdk')"
    return await session.query(table, "SELECT * FROM {} WHERE " + condition)


def _translated(table: str, row: dict[str, Any]) -> dict[str, Any]:
    identifier = row["connector_id"]
    current = scoped_id(identifier)
    changed = current != identifier
    if table in _TAGGED:
        if row["connector_kind"] == "sdk" or changed != (row["connector_kind"] == "portable"):
            raise PersistenceStartupError(f"SDK migration: conflicting connector identity in {table}")
        if changed:
            return {**row, "connector_id": current, "connector_kind": "sdk"}
    return {**row, "connector_id": current}


async def _check_identities(session: UpgradeSession) -> None:
    for table in _OTHER:
        for row in await session.query(table, "SELECT connector_id FROM {}"):
            if scoped_id(row["connector_id"]) != row["connector_id"]:
                raise PersistenceStartupError(f"SDK migration: conflicting connector identity in {table}")
    for table in (*_SHARED, *_TAGGED):
        fields = "connector_id, connector_kind" if table in _TAGGED else "connector_id"
        for row in await session.query(table, f"SELECT DISTINCT {fields} FROM {{}}"):
            _translated(table, row)


async def _move_scoped_rows(session: UpgradeSession, table: str) -> None:
    rows = await _scoped_rows(session, table)
    expected = Counter(frozenset(_translated(table, row).items()) for row in rows)
    if table == DESCRIPTIONS:
        await session.replace_description_constraint()
    else:
        kind = ", connector_kind = 'sdk'" if table in _TAGGED else ""
        for old in {row["connector_id"] for row in rows}:
            current = scoped_id(old)
            if current != old:
                await session.query(
                    table, f"UPDATE {{}} SET connector_id = %s{kind} WHERE connector_id = %s RETURNING connector_id",
                    current, old,
                )
    migrated = await _scoped_rows(session, table)
    if Counter(frozenset(row.items()) for row in migrated) != expected:
        raise PersistenceStartupError(f"SDK migration: incomplete identity update in {table}")


async def _settings(session: UpgradeSession) -> None:
    for row in await session.query("system_settings", "SELECT singleton, settings FROM {}"):
        settings = upgrade_settings(row["settings"])
        if settings == row["settings"]:
            continue
        result = await session.query(
            "system_settings", "UPDATE {} SET settings = %s WHERE singleton = %s RETURNING settings",
            settings, row["singleton"],
        )
        if result != [{"settings": settings}]:
            raise PersistenceStartupError("SDK migration: incomplete settings update")


async def _reviews(session: UpgradeSession) -> None:
    after = ""
    while rows := await session.query(
        _REVIEWS, "SELECT interaction_id, payload, expires_at, target_key FROM {} "
        "WHERE interaction_id > %s ORDER BY interaction_id LIMIT 100", after,
    ):
        for row in rows:
            after = row["interaction_id"]
            updated = upgrade_review(row.copy())
            if updated == row:
                continue
            result = await session.query(
                _REVIEWS, "UPDATE {} SET payload = %s, expires_at = %s, target_key = %s "
                "WHERE interaction_id = %s RETURNING interaction_id, payload, expires_at, target_key",
                updated["payload"], updated["expires_at"], updated["target_key"], after,
            )
            if result != [updated]:
                raise PersistenceStartupError("SDK migration: incomplete review update")


async def upgrade_sdk_records(session: UpgradeSession) -> None:
    await _check_identities(session)
    try:
        await _settings(session)
        await _reviews(session)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise PersistenceStartupError("SDK migration: invalid saved connector settings or administrator review") from None
    for table in (*_SHARED, *_TAGGED):
        await _move_scoped_rows(session, table)
