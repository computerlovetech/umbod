import json
from itertools import batched
from typing import Generic

from pydantic import JsonValue, TypeAdapter

from umbod.core.persistence import (
    AllFields,
    AllOf,
    DatabaseSession,
    DeleteQuery,
    Equals,
    OneOf,
    PersistenceDecodingError,
    Query,
    ReadSession,
    Unordered,
    UpsertCommand,
)

from .models import (
    ActionT,
    GrantAddition,
    GrantName,
    GrantResource,
    Grant,
    GrantTarget,
    ResourceT,
    validate_grant_name,
)
from .registry import GrantTargetRegistry
from .sources import GrantTargetNotFound, resolve_grant_sources
from .schema import (
    GRANT_ACTION,
    GRANT_RESOURCE_KEY,
    GRANT_RESOURCE_KIND,
    GRANT_RESOURCE_SCOPE,
    GRANT_TABLE,
    MAX_RESOURCE_KEY_LENGTH,
    GrantRow,
    matches_target,
)


_JSON_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


class GrantResourceTooLong(ValueError):
    pass


def _canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def canonical_resource_key(resource: GrantResource) -> str:
    fields = _JSON_OBJECT.validate_python(
        resource.canonical_identity_fields(), strict=True
    )
    key = _canonical_json({**fields, "kind": resource.kind})
    if len(key) > MAX_RESOURCE_KEY_LENGTH:
        raise GrantResourceTooLong(
            f"Grant resource identity exceeds {MAX_RESOURCE_KEY_LENGTH} bytes"
        )
    return key


async def delete_explicit_grants_for_target(
    session: DatabaseSession,
    target: GrantTarget,
    *, registry: GrantTargetRegistry,
) -> None:
    registry.adapter(target)
    await session.delete(GRANT_TABLE, DeleteQuery(matches_target(target)))


class DatabaseGrantReader(Generic[ResourceT, ActionT]):
    def __init__(
        self,
        session: ReadSession,
        kind: GrantName,
        grant_type: type[Grant[ResourceT, ActionT]],
        *, registry: GrantTargetRegistry,
    ) -> None:
        self._registry = registry
        self._session = session
        self._kind = validate_grant_name(kind)
        self._grant_type = grant_type
        self._resource_adapter: TypeAdapter[ResourceT] = TypeAdapter(
            grant_type.model_fields["resource"].rebuild_annotation()
        )

    async def list_for_target(
        self, target: GrantTarget
    ) -> tuple[Grant[ResourceT, ActionT], ...]:
        self._registry.adapter(target)
        return await self._list(
            AllOf((matches_target(target), Equals(GRANT_RESOURCE_KIND, self._kind)))
        )

    def _scope(self, scope: str) -> AllOf[GrantRow]:
        return AllOf(
            (
                Equals(GRANT_RESOURCE_KIND, self._kind),
                Equals(GRANT_RESOURCE_SCOPE, scope),
            )
        )

    async def list_for_scope(self, scope: str) -> tuple[Grant[ResourceT, ActionT], ...]:
        return await self._list(self._scope(scope))

    async def _list(
        self, predicate: AllOf[GrantRow]
    ) -> tuple[Grant[ResourceT, ActionT], ...]:
        rows = await self._session.find_many(
            GRANT_TABLE, Query(predicate, AllFields(), Unordered())
        )
        return tuple(
            self._decode(row)
            for row in sorted(
                rows,
                key=lambda row: (
                    row.target_kind,
                    row.target_id,
                    row.resource_key,
                    row.action,
                ),
            )
        )

    def _decode(self, row: GrantRow) -> Grant[ResourceT, ActionT]:
        try:
            grant = self._grant_type.model_validate_json(
                _canonical_json(
                    {
                        "target": row.target().model_dump(),
                        "resource": json.loads(row.resource_key),
                        "action": row.action,
                    }
                ),
                strict=True,
                by_name=True,
            )
            if row != self._encode(grant, self._resource_key(grant.resource)):
                raise ValueError("Stored grant identity is not canonical")
        except (ValueError, TypeError, RecursionError) as error:
            raise PersistenceDecodingError(
                GRANT_TABLE.name, "resource_key", error
            ) from error
        self._registry.adapter(grant.target)
        return grant

    def _encode(self, grant: Grant[ResourceT, ActionT], resource_key: str) -> GrantRow:
        return GrantRow(
            target_kind=grant.target.kind,
            target_id=grant.target.target_id,
            resource_kind=self._kind,
            resource_key=resource_key,
            action=grant.action,
            resource_scope=grant.resource.storage_scope,
        )

    def _resource_key(self, resource: GrantResource) -> str:
        if resource.kind != self._kind:
            raise ValueError("Grant resource kind does not match the store kind")
        return canonical_resource_key(resource)


class DatabaseGrantStore(DatabaseGrantReader[ResourceT, ActionT]):
    def __init__(
        self,
        session: DatabaseSession,
        kind: GrantName,
        grant_type: type[Grant[ResourceT, ActionT]],
        *, registry: GrantTargetRegistry,
    ) -> None:
        super().__init__(session, kind, grant_type, registry=registry)
        self._write_session = session

    async def add(self, grant: Grant[ResourceT, ActionT]) -> GrantAddition:
        return await self.add_many((grant,))

    async def add_many(
        self, grants: tuple[Grant[ResourceT, ActionT], ...]
    ) -> GrantAddition:
        rows = tuple(self._validated_row(grant) for grant in grants)
        if not rows:
            raise ValueError("Expected at least one grant")
        target = rows[0].target()
        if any(row.target() != target for row in rows):
            raise ValueError("Grant additions require a single target")
        try:
            await resolve_grant_sources(
                self._write_session, target, registry=self._registry
            )
        except GrantTargetNotFound:
            return GrantAddition.TARGET_NOT_FOUND
        for row in rows:
            await self._write_session.upsert(
                GRANT_TABLE, UpsertCommand(key=row.key(), row=row)
            )
        return GrantAddition.STORED

    async def revoke(self, grant: Grant[ResourceT, ActionT]) -> bool:
        row = self._validated_row(grant)
        predicate = AllOf(
            (
                matches_target(row.target()),
                Equals(GRANT_RESOURCE_KIND, row.resource_kind),
                Equals(GRANT_RESOURCE_KEY, row.resource_key),
                Equals(GRANT_ACTION, row.action),
            )
        )
        return await self._write_session.delete(GRANT_TABLE, DeleteQuery(predicate)) > 0

    async def revoke_resource(self, resource: ResourceT) -> int:
        validated = self._resource_adapter.validate_python(
            resource, strict=True, by_name=True
        )
        predicate = AllOf(
            (
                Equals(GRANT_RESOURCE_KIND, self._kind),
                Equals(GRANT_RESOURCE_KEY, self._validated_resource_key(validated)),
            )
        )
        return await self._write_session.delete(GRANT_TABLE, DeleteQuery(predicate))

    async def revoke_scope(self, scope: str) -> int:
        return await self._write_session.delete(
            GRANT_TABLE, DeleteQuery(self._scope(scope))
        )

    async def revoke_resources(self, scope: str, resources: set[ResourceT]) -> int:
        keys = sorted(self._validated_resource_key(resource) for resource in resources)
        removed = 0
        for batch in batched(keys, 200):
            predicate = AllOf((self._scope(scope), OneOf(GRANT_RESOURCE_KEY, batch)))
            removed += await self._write_session.delete(
                GRANT_TABLE, DeleteQuery(predicate)
            )
        return removed

    def _validated_row(self, grant: Grant[ResourceT, ActionT]) -> GrantRow:
        validated = self._grant_type.model_validate(grant, strict=True, by_name=True)
        self._registry.adapter(validated.target)
        return self._encode(validated, self._validated_resource_key(validated.resource))

    def _validated_resource_key(self, resource: ResourceT) -> str:
        key = self._resource_key(resource)
        if (
            self._resource_adapter.validate_json(key, strict=True, by_name=True)
            != resource
        ):
            raise ValueError("Grant resource identity does not round-trip")
        return key
