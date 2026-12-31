from typing import Self

from pydantic import ConfigDict, model_validator

from umbod.core.persistence import ReadSession
from umbod.proxies import Model

from ..models import NodeId, Permission, Principal, PrincipalType
from ..namespaces.models import NamespacePolicy


class ResolvedIdentity(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user: Principal
    groups: frozenset[Principal]

    @model_validator(mode="after")
    def validate_principal_types(self) -> Self:
        if self.user.type != PrincipalType.USER:
            raise ValueError("Resolved user must be a USER principal")
        if any(group.type != PrincipalType.GROUP for group in self.groups):
            raise ValueError("Resolved groups must be GROUP principals")
        return self

    async def in_session(self, _session: ReadSession) -> "ResolvedIdentity":
        return self

    def namespace_permissions(self, policy: NamespacePolicy) -> frozenset[Permission]:
        return policy.permissions(self.principals)

    @property
    def actor(self) -> Principal:
        return self.user

    @property
    def principals(self) -> frozenset[Principal]:
        return self.groups | {self.user}


class UnresolvedIdentity(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AuthorizationDecision(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    permission: Permission
    allowed: bool
