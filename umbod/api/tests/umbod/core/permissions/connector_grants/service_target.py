from typing import cast
from uuid import uuid4

from umbod.core.credential_expiry import CredentialExpiry, NeverExpires
from umbod.core.group_grants.authorization import InvalidManagedCredential
from umbod.core.group_grants.lifecycle import delete_target_grants_in_session
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import (
    DEFAULT_TARGET_REGISTRY,
    GrantSources,
    GrantTargetNotFound,
    GrantTargetRegistry,
    ManagedCredential,
    TargetPolicy,
    TargetRegistration,
    VerifiedCredential,
)
from umbod.core.groups.models import GroupInstance
from umbod.core.identity import UuidHex
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    InsertCommand,
    KeyCodec,
    PydanticJsonCodec,
    Query,
    ReadSession,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
    TransactionMode,
    Unordered,
    UpsertCommand,
)
from umbod.proxies import Model, PydanticModel


class _Memberships(Model):
    groups: tuple[GroupInstance, ...]


class _RecipientKey(Model):
    kind: str
    target_id: UuidHex


class _Recipient(_RecipientKey):
    memberships: _Memberships


_IDENTITY = TableIdentity("test_recipients")
_KIND = Field[_Recipient, str](_IDENTITY, "kind", TextCodec())
_ID = Field[_Recipient, str](_IDENTITY, "target_id", TextCodec())
_MEMBERSHIPS = Field[_Recipient, _Memberships](
    _IDENTITY, "memberships", PydanticJsonCodec(_Memberships)
)
_FIELDS = cast(tuple[Field[_Recipient, object], ...], (_KIND, _ID, _MEMBERSHIPS))
_RECIPIENTS = Table(_IDENTITY, RowCodec(_Recipient, _FIELDS), KeyCodec(_RecipientKey, _FIELDS[:2]))


class _Directory:
    kind: str
    policy: TargetPolicy

    def _match(self, target: GrantTarget) -> AllOf[_Recipient]:
        if target.kind != self.kind:
            raise GrantTargetNotFound
        return AllOf((Equals(_KIND, self.kind), Equals(_ID, target.target_id)))

    async def resolve(self, session: ReadSession, target: GrantTarget) -> GrantSources:
        row = await session.find_one(
            _RECIPIENTS, Query(self._match(target), AllFields(), Unordered())
        )
        if row is None:
            raise GrantTargetNotFound
        return GrantSources(target, row.memberships.groups)

    async def create(
        self, database: Database, identifier: str, groups: tuple[GroupInstance, ...],
    ) -> GrantTarget:
        await database.ensure_schema((cast(Table[PydanticModel, PydanticModel], _RECIPIENTS),))
        row = _Recipient(kind=self.kind, target_id=identifier, memberships=_Memberships(groups=groups))
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            if not await session.insert(_RECIPIENTS, InsertCommand(row=row)):
                raise ValueError("Duplicate recipient")
        return GrantTarget(kind=self.kind, target_id=identifier)

    async def set_memberships(
        self, database: Database, target: GrantTarget, groups: tuple[GroupInstance, ...],
    ) -> None:
        key = _RecipientKey(kind=self.kind, target_id=target.target_id)
        row = _Recipient(kind=self.kind, target_id=target.target_id, memberships=_Memberships(groups=groups))
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await self.resolve(session, target)
            await session.upsert(_RECIPIENTS, UpsertCommand(key=key, row=row))

    async def remove_in_session(
        self, session: DatabaseSession, target: GrantTarget, registry: GrantTargetRegistry,
    ) -> None:
        match = self._match(target)
        await delete_target_grants_in_session(session, target, registry=registry)
        if not await session.delete(_RECIPIENTS, DeleteQuery(match)):
            raise GrantTargetNotFound

    async def remove(
        self, database: Database, target: GrantTarget, registry: GrantTargetRegistry,
    ) -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await self.remove_in_session(session, target, registry)


class NonLoginAdapter(_Directory):
    kind = "recipient_test"
    policy = TargetPolicy(
        administration="replacement",
        domains=frozenset({"skills", "filesystem"}),
        opt_in=frozenset({"skills"}),
    )

    def registration(self) -> TargetRegistration:
        return TargetRegistration(self.kind, self.policy, self.resolve, None, None)


class ServiceAdapter(_Directory):
    kind = "service_test"
    policy = TargetPolicy(
        administration="replacement",
        domains=frozenset({"connectors", "skills"}),
        opt_in=frozenset({"skills"}),
    )

    def __init__(self) -> None:
        self.credential_id: UuidHex = uuid4().hex
        self.expires_at: CredentialExpiry = NeverExpires.NEVER
        self.revoked = False

    def registration(self) -> TargetRegistration:
        return TargetRegistration(self.kind, self.policy, self.resolve, self.verify, None)

    async def verify(
        self, session: ReadSession, credential: ManagedCredential,
    ) -> VerifiedCredential:
        if (
            self.revoked
            or credential.target.kind != self.kind
            or credential.credential_id != self.credential_id
            or credential.audience != "umbod:mcp"
        ):
            raise InvalidManagedCredential
        try:
            sources = await self.resolve(session, credential.target)
        except GrantTargetNotFound as error:
            raise InvalidManagedCredential from error
        return VerifiedCredential(sources, self.expires_at)


class RoutableService(ServiceAdapter):
    policy = TargetPolicy(
        administration="replacement",
        domains=ServiceAdapter.policy.domains | {"tool_exposure"},
        opt_in=ServiceAdapter.policy.opt_in | {"tool_exposure"},
    )


def service_registry(adapter: ServiceAdapter) -> GrantTargetRegistry:
    return GrantTargetRegistry((*DEFAULT_TARGET_REGISTRY.adapters, adapter.registration()))
