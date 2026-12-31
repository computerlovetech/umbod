import json
from dataclasses import dataclass, replace
from hashlib import sha256

from pydantic import ConfigDict, ValidationError

from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import (
    AdministratorPrincipal,
)
from umbod.core.group_grants.gates import domain_enabled, set_domain_enabled
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.sources import resolve_grant_sources
from umbod.core.groups.models import GroupInstanceId
from umbod.core.persistence import Database, NoFilter, ReadSession, TransactionMode
from umbod.proxies import Model

from .grant_catalogue import PublishedSkillMetadata
from .grant_catalogue_store import PublishedCatalogue, read_published_catalogue
from .grant_reader import ordered_refs, read_skill_refs
from .grant_store import SkillGrantDelta
from .grants import SkillGrantFailure, SkillRef


class InvalidSkillGrant(ValueError):
    pass


class SkillGrantConflict(Exception):
    pass


class InheritedSkillGrants(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group_id: str
    instance_id: GroupInstanceId
    skills: tuple[SkillRef, ...]


@dataclass(frozen=True, slots=True)
class SkillGrantSnapshot:
    target: GrantTarget
    etag: str
    enabled: bool
    requires_opt_in: bool
    items: tuple[PublishedSkillMetadata, ...]
    direct: tuple[SkillRef, ...]
    inherited: tuple[InheritedSkillGrants, ...]
    effective: tuple[SkillRef, ...]


@dataclass(frozen=True, slots=True)
class _SkillState:
    target: GrantTarget
    enabled: bool
    requires_opt_in: bool
    catalogue: PublishedCatalogue
    direct: tuple[SkillRef, ...]
    inherited: tuple[InheritedSkillGrants, ...]

    def etag(self) -> str:
        data = {
            "target": self.target.model_dump(mode="json"),
            "enabled": self.enabled,
            "requires_opt_in": self.requires_opt_in,
            "direct": [ref.model_dump(mode="json") for ref in self.direct],
            "inherited": [group.model_dump(mode="json") for group in self.inherited],
            "catalogue": self.catalogue.versions,
        }
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode()).hexdigest()

    def snapshot(self) -> SkillGrantSnapshot:
        granted = set(self.direct)
        for group in self.inherited:
            granted.update(group.skills)
        return SkillGrantSnapshot(
            target=self.target,
            etag=self.etag(),
            enabled=self.enabled,
            requires_opt_in=self.requires_opt_in,
            items=self.catalogue.items,
            direct=self.direct,
            inherited=self.inherited,
            effective=ordered_refs(granted & self.catalogue.references)
            if self.enabled
            else (),
        )

    def replacement(
        self, expected_etag: str, enabled: bool, direct: tuple[SkillRef, ...]
    ) -> SkillGrantDelta:
        if expected_etag != self.etag():
            raise SkillGrantConflict()
        if not isinstance(enabled, bool) or not (self.requires_opt_in or enabled):
            raise InvalidSkillGrant("Invalid Skills opt-in")
        try:
            requested = frozenset(
                SkillRef.model_validate(ref, strict=True) for ref in direct
            )
        except ValidationError:
            raise InvalidSkillGrant("Invalid skill reference") from None
        if len(requested) != len(direct):
            raise InvalidSkillGrant("Duplicate skill reference")
        previous = frozenset(self.direct)
        delta = SkillGrantDelta(requested - previous, previous - requested)
        valid = self.catalogue.validate_additions(delta.additions)
        if valid is SkillGrantFailure.PUBLICATION_NOT_CURRENT:
            raise SkillGrantConflict()
        if valid is not True:
            raise InvalidSkillGrant("Skill not published")
        return delta


class SkillGrantManagementService:
    def __init__(
        self,
        database: Database,
        access: AdministratorAccess,
        *, registry: GrantTargetRegistry,
    ) -> None:
        self._database = database
        self._access = access
        self._registry = registry

    async def _state(self, session: ReadSession, target: GrantTarget) -> _SkillState:
        policy = self._registry.require_recipient(target, "skills")
        sources = await resolve_grant_sources(session, target, registry=self._registry)
        inherited: list[InheritedSkillGrants] = []
        for group, source in zip(
            sources.groups, sources.inherited_targets, strict=True
        ):
            inherited.append(
                InheritedSkillGrants(
                    group_id=group.group_id,
                    instance_id=group.instance_id,
                    skills=await read_skill_refs(
                        session, source, registry=self._registry
                    ),
                )
            )
        return _SkillState(
            target=sources.direct_target,
            enabled=await domain_enabled(
                session, target, "skills", registry=self._registry
            ),
            requires_opt_in="skills" in policy.opt_in,
            catalogue=await read_published_catalogue(session, NoFilter()),
            direct=await read_skill_refs(
                session, sources.direct_target, registry=self._registry
            ),
            inherited=tuple(inherited),
        )

    async def read(
        self, principal: AdministratorPrincipal, target: GrantTarget
    ) -> SkillGrantSnapshot:
        self._access.require(principal)
        async with self._database.read_session() as session:
            current = await self._state(session, target)
            return current.snapshot()

    async def replace(
        self,
        principal: AdministratorPrincipal,
        target: GrantTarget,
        expected_etag: str,
        enabled: bool,
        direct: tuple[SkillRef, ...],
    ) -> SkillGrantSnapshot:
        self._access.require(principal)
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            current = await self._state(session, target)
            delta = current.replacement(expected_etag, enabled, direct)
            await delta.apply(session, target, registry=self._registry)
            if enabled != current.enabled:
                await set_domain_enabled(
                    session, target, "skills", enabled, registry=self._registry
                )
            saved = (frozenset(current.direct) - delta.removals) | delta.additions
            return replace(
                current, enabled=enabled, direct=ordered_refs(saved)
            ).snapshot()
