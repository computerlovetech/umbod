import json
from typing import Generic

from pydantic import JsonValue, TypeAdapter

from umbod.core.groups.models import GroupInstanceId
from umbod.core.groups.stores.reads import group_instance_exists
from umbod.core.persistence import (
    AllFields,
    AllOf,
    DatabaseSession,
    DeleteQuery,
    Equals,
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
    GroupGrant,
    ResourceT,
    validate_grant_name,
)
from .schema import (
    GRANT_ACTION,
    GRANT_GROUP_INSTANCE_ID,
    GRANT_RESOURCE_KEY,
    GRANT_RESOURCE_KIND,
    GROUP_GRANT_TABLE,
    MAX_RESOURCE_KEY_LENGTH,
    GroupGrantRow,
)


_JSON_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


class GrantResourceTooLong(ValueError):
    pass


def _canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


class DatabaseGroupGrantReader(Generic[ResourceT, ActionT]):
    def __init__(
        self,
        session: ReadSession,
        kind: GrantName,
        grant_type: type[GroupGrant[ResourceT, ActionT]],
    ) -> None:
        self._session = session
        self._kind = validate_grant_name(kind)
        self._grant_type = grant_type
        self._resource_adapter: TypeAdapter[ResourceT] = TypeAdapter(
            grant_type.model_fields["resource"].rebuild_annotation()
        )

    async def list_for_group(
        self, instance_id: GroupInstanceId
    ) -> tuple[GroupGrant[ResourceT, ActionT], ...]:
        predicate = AllOf(
            (
                Equals(GRANT_GROUP_INSTANCE_ID, instance_id),
                Equals(GRANT_RESOURCE_KIND, self._kind),
            )
        )
        rows = await self._session.find_many(
            GROUP_GRANT_TABLE, Query(predicate, AllFields(), Unordered())
        )
        return tuple(
            self._decode(row)
            for row in sorted(rows, key=lambda row: (row.resource_key, row.action))
        )

    def _decode(self, row: GroupGrantRow) -> GroupGrant[ResourceT, ActionT]:
        try:
            grant = self._grant_type.model_validate_json(
                _canonical_json(
                    {
                        "group_instance_id": row.group_instance_id,
                        "resource": json.loads(row.resource_key),
                        "action": row.action,
                    }
                ),
                strict=True,
                by_name=True,
            )
            if (
                row.group_instance_id,
                row.resource_kind,
                row.resource_key,
                row.action,
            ) != (
                grant.group_instance_id,
                self._kind,
                self._resource_key(grant.resource),
                grant.action,
            ):
                raise ValueError("Stored grant identity is not canonical")
        except (ValueError, TypeError, RecursionError) as error:
            raise PersistenceDecodingError(
                GROUP_GRANT_TABLE.name, "resource_key", error
            ) from error
        return grant

    def _resource_key(self, resource: GrantResource) -> str:
        if resource.kind != self._kind:
            raise ValueError("Grant resource kind does not match the store kind")
        fields = _JSON_OBJECT.validate_python(
            resource.canonical_identity_fields(), strict=True
        )
        key = _canonical_json({**fields, "kind": resource.kind})
        if len(key) > MAX_RESOURCE_KEY_LENGTH:
            raise GrantResourceTooLong(
                f"Grant resource identity exceeds {MAX_RESOURCE_KEY_LENGTH} bytes"
            )
        return key


class DatabaseGroupGrantStore(DatabaseGroupGrantReader[ResourceT, ActionT]):
    def __init__(
        self,
        session: DatabaseSession,
        kind: GrantName,
        grant_type: type[GroupGrant[ResourceT, ActionT]],
    ) -> None:
        super().__init__(session, kind, grant_type)
        self._write_session = session

    async def add(self, grant: GroupGrant[ResourceT, ActionT]) -> GrantAddition:
        row = self._validated_row(grant)
        if not await group_instance_exists(self._write_session, row.group_instance_id):
            return GrantAddition.GROUP_NOT_FOUND
        await self._write_session.upsert(
            GROUP_GRANT_TABLE, UpsertCommand(key=row, row=row)
        )
        return GrantAddition.STORED

    async def revoke(self, grant: GroupGrant[ResourceT, ActionT]) -> bool:
        row = self._validated_row(grant)
        predicate = AllOf(
            (
                Equals(GRANT_GROUP_INSTANCE_ID, row.group_instance_id),
                Equals(GRANT_RESOURCE_KIND, row.resource_kind),
                Equals(GRANT_RESOURCE_KEY, row.resource_key),
                Equals(GRANT_ACTION, row.action),
            )
        )
        return (
            await self._write_session.delete(GROUP_GRANT_TABLE, DeleteQuery(predicate))
            > 0
        )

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
        return await self._write_session.delete(
            GROUP_GRANT_TABLE, DeleteQuery(predicate)
        )

    def _validated_row(self, grant: GroupGrant[ResourceT, ActionT]) -> GroupGrantRow:
        validated = self._grant_type.model_validate(grant, strict=True, by_name=True)
        return GroupGrantRow(
            group_instance_id=validated.group_instance_id,
            resource_kind=self._kind,
            resource_key=self._validated_resource_key(validated.resource),
            action=validated.action,
        )

    def _validated_resource_key(self, resource: ResourceT) -> str:
        key = self._resource_key(resource)
        if (
            self._resource_adapter.validate_json(key, strict=True, by_name=True)
            != resource
        ):
            raise ValueError("Grant resource identity does not round-trip")
        return key
