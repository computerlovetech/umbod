from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Literal

from fastmcp.server.auth import AccessToken

from umbod.core.connectors.sdk.draft_validation.models import ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.runtime_projection import (
    SdkAdmission, SdkCapabilityDescriptor, SdkIneligible, read_sdk_admission,
)
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.core.invocation.policy import (
    ConnectorInvocationDenied, ConnectorInvocationPolicyKey, ConnectorInvocationPolicyRecord,
)
from umbod.core.invocation.policy_store import read_effective_connector_invocation_policy
from umbod.core.persistence import Database, ReadSession
from umbod.core.system_settings.provider_exposure import read_exposure_state
from umbod.core.tool_exposure import ExposureMode
from umbod.mcp.auth.capability_permissions import ExactCapabilityGrants, PersistedCapabilityAuthority

from .request import SdkRequestCaller
from .target_execution import AdmittedTarget, ExecutionTargets


class AdmissionDenied(ConnectorInvocationDenied):
    pass


class ReadAccess(Enum):
    AUTHORIZED = auto()


type Route = ExposureMode | Literal["read"]


@dataclass(frozen=True, slots=True)
class Admission:
    state: SdkAdmission
    policy: ConnectorInvocationPolicyRecord | ReadAccess
    targets: tuple[AdmittedTarget[Any], ...]
    grants: ExactCapabilityGrants
    route: Route

    @property
    def evidence(self) -> dict[str, object]:
        versions = {
            target.strategy.approval_field: target.versions
            for target in self.targets if target.snapshot.configured
        }
        return {
            "sdk_revision": str(self.state.pin.revision.revision_id),
            "configuration_generation": str(self.state.configuration.generation),
            "publication_revision": self.state.publication_revision,
            "activation_stamp": self.state.activation_stamp,
            "grant_ids": sorted(grant_id for _, grant_id in self.grants),
            **versions,
        }

    def matches(self, other: Admission) -> bool:
        return (
            self == other
            and self.state.inventory.capabilities.matches(other.state.inventory.capabilities)
            and json_snapshot(self.state.configuration.values) == json_snapshot(other.state.configuration.values)
        )


class SdkAccess:
    def __init__(
        self, database: Database, authority: PersistedCapabilityAuthority, caller: SdkRequestCaller,
        targets: ExecutionTargets, default_mode: ExposureMode,
    ) -> None:
        self._database = database
        self._authority = authority
        self._caller = caller
        self._targets = targets
        self._default_mode = default_mode

    def token(self) -> AccessToken:
        token = self._caller.current_token()
        if token is None:
            raise AdmissionDenied()
        return token

    async def admit(
        self, token: AccessToken, descriptor: SdkCapabilityDescriptor, route: Route,
    ) -> Admission:
        current = await self._resolve(token, descriptor, route)
        if current.state.descriptor.revision_id != descriptor.revision_id:
            raise AdmissionDenied()
        return current

    async def begin_tool(
        self, token: AccessToken, descriptor: SdkCapabilityDescriptor, route: ExposureMode,
    ) -> Admission:
        declaration = descriptor.capability.declaration
        if not isinstance(declaration, ValidatedToolSnapshot) or declaration.upload:
            raise AdmissionDenied()
        current = await self._resolve(token, descriptor, route)
        if current.state.descriptor.revision_id != descriptor.revision_id and (
            not isinstance(current.policy, ConnectorInvocationPolicyRecord) or current.policy.mode != "direct"
        ):
            raise AdmissionDenied()
        return current

    async def _resolve(
        self, token: AccessToken, descriptor: SdkCapabilityDescriptor, route: Route,
    ) -> Admission:
        ref = descriptor.permission_ref
        async with self._database.read_session() as session:
            grants = await self._authority.exact_grants(session, token, ref)
            if not grants:
                raise AdmissionDenied()
            state = await read_sdk_admission(
                session, descriptor.connector_id, ref.capability_kind, ref.capability_key,
            )
            if isinstance(state, SdkIneligible) or not _same_route(state.descriptor, descriptor):
                raise AdmissionDenied()
            groups = frozenset(group for group, _ in grants)
            policy = await self._policy(session, state.descriptor, route, groups)
            targets = await self._targets.admit(session, descriptor.connector_id, state.pin)
            if not targets:
                raise AdmissionDenied()
        if self.token() is not token:
            raise AdmissionDenied()
        return Admission(state, policy, targets, grants, route)

    async def _policy(
        self, session: ReadSession, descriptor: SdkCapabilityDescriptor, route: Route, groups: frozenset[str],
    ) -> ConnectorInvocationPolicyRecord | ReadAccess:
        ref = descriptor.permission_ref
        if ref.capability_kind != "tool":
            if route != "read":
                raise AdmissionDenied()
            return ReadAccess.AUTHORIZED
        exposure = await read_exposure_state(session, f"connector:{ref.connector_id}", self._default_mode)
        mode = "direct" if descriptor.direct_only else exposure.policy.effective(groups).mode
        if route != mode:
            raise AdmissionDenied()
        key = ConnectorInvocationPolicyKey("sdk", ref.connector_id, ref.capability_key)
        return await read_effective_connector_invocation_policy(session, key)


def _same_route(current: SdkCapabilityDescriptor, expected: SdkCapabilityDescriptor) -> bool:
    return (
        current.direct_only == expected.direct_only
        and current.capability == expected.capability
        and json_snapshot(current.capability.declaration.model_dump())
        == json_snapshot(expected.capability.declaration.model_dump())
    )
