import json
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from typing import Literal

from pydantic import TypeAdapter

from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups.models import GroupInstanceId
from umbod.core.persistence import Database, ReadSession, TransactionMode
from umbod.core.system_settings.models import ConnectorProviderKey
from umbod.core.system_settings.store import read_settings_in_session
from umbod.core.system_settings.target_exposure import replace_target_exposure_in_session
from umbod.core.tool_exposure import (
    ExposureDefaults, ExposureMode, ExposureState, ProviderExposure, resolve_exposure,
)

from .authority import ConnectorGrantSnapshot, read_connector_grants_in_session
from .domain import ConnectorCapabilityRef
from .stores.eligibility import permitted_exposure
from .stores.provider_inventory import ProviderInventory, eligible_inventory


class TargetExposureConflict(Exception):
    pass


class InvalidTargetExposure(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ExposureOverride:
    provider_key: str
    mode: ExposureMode


@dataclass(frozen=True, slots=True)
class ExposureGroup:
    group_id: str
    instance_id: GroupInstanceId
    mode: ExposureMode
    inherited_default: bool


@dataclass(frozen=True, slots=True)
class ExposureOperation:
    operation: str
    direct_grant: bool
    groups: tuple[ExposureGroup, ...]
    mode: ExposureMode
    source: Literal["enforced_direct", "target", "groups", "default"]


@dataclass(frozen=True, slots=True)
class ExposureProvider:
    provider_key: str
    display_name: str
    available: bool
    direct_only: bool
    default_mode: ExposureMode
    operations: tuple[ExposureOperation, ...]


@dataclass(frozen=True, slots=True)
class TargetExposureSnapshot:
    target: GrantTarget
    etag: str
    enabled: bool
    requires_opt_in: bool
    overrides: tuple[ExposureOverride, ...]
    providers: tuple[ExposureProvider, ...]


_MODE = TypeAdapter(ExposureMode)
_PROVIDER = TypeAdapter(ConnectorProviderKey)


def _replacement(
    current: TargetExposureSnapshot, enabled: bool, overrides: tuple[ExposureOverride, ...],
) -> dict[str, ExposureMode]:
    if not isinstance(enabled, bool) or not (current.requires_opt_in or enabled):
        raise InvalidTargetExposure("Invalid exposure opt-in")
    if not isinstance(overrides, tuple):
        raise InvalidTargetExposure("Invalid overrides")
    available = {item.provider_key: item for item in current.providers if item.available}
    requested: dict[str, ExposureMode] = {}
    saved = set(current.overrides)
    for choice in overrides:
        if (
            not isinstance(choice, ExposureOverride)
            or not _PROVIDER.validator.isinstance_python(choice.provider_key, strict=True)
            or not _MODE.validator.isinstance_python(choice.mode, strict=True)
        ):
            raise InvalidTargetExposure("Invalid override")
        key = choice.provider_key
        if key in requested:
            raise InvalidTargetExposure("Duplicate provider")
        if choice not in saved:
            if key not in available:
                raise InvalidTargetExposure("Unavailable provider")
            if not permitted_exposure(choice.mode, direct_only=available[key].direct_only):
                raise InvalidTargetExposure("Direct tools required")
        requested[key] = choice.mode
    return requested


@dataclass(frozen=True, slots=True)
class _ProviderPolicy:
    key: str
    policy: ProviderExposure
    direct_only: bool

    def operation(self, grants: ConnectorGrantSnapshot, ref: ConnectorCapabilityRef) -> ExposureOperation:
        granting = grants.granting_groups(ref)
        decision = resolve_exposure(
            self.policy, granting, direct_only=self.direct_only,
            override=grants.target_exposure.active(self.key),
        )
        groups = tuple(
            ExposureGroup(
                group.group_id, group.instance_id,
                self.policy.groups.get(group.group_id, self.policy).mode,
                group.group_id not in self.policy.groups,
            )
            for group in sorted(grants.memberships, key=lambda group: group.group_id)
            if group.group_id in granting
        )
        return ExposureOperation(
            ref.capability_key, ref in grants.direct, groups, decision.mode, decision.source,
        )

    def provider(self, grants: ConnectorGrantSnapshot, inventory: ProviderInventory) -> ExposureProvider:
        operations = tuple(
            self.operation(grants, ref) for ref in grants.capabilities
            if ref.capability_kind == "tool" and ref in inventory.capabilities
            and ref.capability_key.strip() and "*" not in ref.capability_key
        )
        return ExposureProvider(
            self.key, inventory.display_name if operations else self.key,
            bool(operations), self.direct_only, self.policy.mode, operations,
        )


def _etag(
    snapshot: TargetExposureSnapshot, grants: ConnectorGrantSnapshot,
    versions: dict[str, object], defaults: ExposureDefaults,
) -> str:
    evidence = sorted(
        (
            item.ref.connector_id, item.ref.capability_kind, item.ref.capability_key,
            item.source.kind, item.source.target_id, item.grant_id,
        )
        for item in grants.evidence
    )
    data = {
        "target": grants.target.model_dump(mode="json"),
        "enabled": snapshot.enabled,
        "requires_opt_in": snapshot.requires_opt_in,
        "overrides": [asdict(item) for item in snapshot.overrides],
        "providers": [asdict(item) for item in snapshot.providers],
        "memberships": sorted((group.group_id, group.instance_id) for group in grants.memberships),
        "revision": grants.revision,
        "evidence": evidence,
        "versions": versions,
        "default": defaults.mode,
    }
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


class TargetExposureManagementService:
    def __init__(
        self, database: Database, access: AdministratorAccess, defaults: ExposureDefaults,
        *, registry: GrantTargetRegistry,
    ) -> None:
        self._database = database
        self._access = access
        self._defaults = defaults
        self._registry = registry

    async def _snapshot(self, session: ReadSession, target: GrantTarget) -> TargetExposureSnapshot:
        policy = self._registry.require_recipient(target, "tool_exposure")
        grants = await read_connector_grants_in_session(session, target, registry=self._registry)
        saved = grants.target_exposure
        ids = frozenset(
            {
                tool.connector_id for tool in grants.tools
                if _PROVIDER.validator.isinstance_python(f"connector:{tool.connector_id}")
            }
            | {key.removeprefix("connector:") for key in saved.overrides}
        )
        inventory = await eligible_inventory(session, ids)
        settings = await read_settings_in_session(session)
        providers: list[ExposureProvider] = []
        versions: dict[str, object] = {}
        for identifier, item in inventory.items():
            key = f"connector:{identifier}"
            state = settings.provider_exposure.get(key, ExposureState.direct())
            enforced = identifier in self._defaults.direct_only
            deployed = state.for_deployment(self._defaults.mode, direct_only=False)
            provider = _ProviderPolicy(key, deployed.policy, enforced or item.direct_only).provider(grants, item)
            versions[key] = (item.generation, state.revision, enforced, item.direct_only)
            if provider.available or key in saved.overrides:
                providers.append(provider)
        snapshot = TargetExposureSnapshot(
            grants.target, "", saved.enabled, "tool_exposure" in policy.opt_in,
            tuple(ExposureOverride(key, mode) for key, mode in sorted(saved.overrides.items())),
            tuple(providers),
        )
        return replace(snapshot, etag=_etag(snapshot, grants, versions, self._defaults))

    async def read(
        self, administrator: AdministratorPrincipal, target: GrantTarget,
    ) -> TargetExposureSnapshot:
        self._access.require(administrator)
        async with self._database.read_session() as session:
            return await self._snapshot(session, target)

    async def replace(
        self, administrator: AdministratorPrincipal, target: GrantTarget, *,
        expected_etag: str, enabled: bool, overrides: tuple[ExposureOverride, ...],
    ) -> TargetExposureSnapshot:
        self._access.require(administrator)
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            current = await self._snapshot(session, target)
            if expected_etag != current.etag:
                raise TargetExposureConflict()
            requested = _replacement(current, enabled, overrides)
            await replace_target_exposure_in_session(
                session, target, enabled=enabled, overrides=requested, registry=self._registry,
            )
            return await self._snapshot(session, target)
