import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass

from umbod.core.group_grants.contracts import DirectoryEntry
from umbod.core.group_grants.models import GrantTarget
from umbod.core.groups.models import Group
from umbod.core.identity_directory.user_models import ObservedUserProfile

from ..group_policy import canonical_grants
from ..models import AccessGrant, Principal, PrincipalType, managed_principal, managed_target
from .models import (
    ManagedSharingRecipient, ManagedSharingTarget, recipient_key,
    GroupSharingRecipient, GroupSharingTarget, NodePolicyState, NodePolicyView,
    SharingGrantSummary, SharingRecipient, SharingScope, SharingTarget, UserSharingRecipient, UserSharingTarget,
)


def local_managed_targets(grants: tuple[AccessGrant, ...], issuer: str) -> frozenset[GrantTarget]:
    targets: set[GrantTarget] = set()
    for grant in grants:
        principal = grant.principal
        if principal.type != PrincipalType.MANAGED or principal.issuer != issuer or not grant.supported:
            continue
        try:
            targets.add(managed_target(principal))
        except ValueError:
            continue
    return frozenset(targets)


@dataclass(frozen=True)
class PolicyProjection:
    grants: tuple[SharingGrantSummary, ...]
    blocked: tuple[SharingTarget, ...]
    editable_principals: frozenset[Principal]
    revision: str
    managed_kinds: tuple[str, ...]

    def view(self, state: NodePolicyState, scope: SharingScope, actor: Principal) -> NodePolicyView:
        return NodePolicyView(
            node_id=state.node.id, revision=self.revision, managed_kinds=self.managed_kinds,
            inheritance=state.inheritance if state.supports_inheritance else "ineligible",
            can_edit_inheritance=state.supports_inheritance and state.ownership.owner == actor,
            grants=tuple(grant for grant in self.grants if grant.recipient.type in scope.recipient_types),
            blocked_recipients=tuple(target for target in self.blocked if target.type in scope.recipient_types),
        )


def bind_recipients(
    issuer: str, groups: tuple[Group, ...], profiles: tuple[ObservedUserProfile, ...], managed: tuple[DirectoryEntry, ...],
) -> Mapping[Principal, SharingRecipient]:
    recipients: dict[Principal, SharingRecipient] = {
        Principal(type=PrincipalType.GROUP, issuer=issuer, id=group.group_id):
        GroupSharingRecipient(type="group", group_id=group.group_id, label=group.label)
        for group in groups if group.group_id.strip()
    }
    recipients.update({
        Principal(type=PrincipalType.USER, issuer=issuer, id=profile.subject):
        UserSharingRecipient(type="user", user_id=profile.user_id, label=profile.name)
        for profile in profiles if profile.issuer == issuer and profile.subject.strip()
    })
    recipients.update({
        managed_principal(entry.target, issuer):
        ManagedSharingRecipient(type="managed", target=entry.target, label=entry.label)
        for entry in managed
    })
    return recipients


def project_grants(
    grants: tuple[AccessGrant, ...], recipients: Mapping[Principal, SharingRecipient],
) -> tuple[SharingGrantSummary, ...]:
    protected = {grant.principal for grant in grants if not grant.supported}
    return tuple(sorted(
        (
            SharingGrantSummary(
                recipient=recipients[grant.principal], permissions=frozenset(grant.permissions), recursive=grant.recursive,
            )
            for grant in grants if grant.principal in recipients and grant.principal not in protected
        ),
        key=lambda grant: recipient_key(grant.recipient),
    ))


def project_policy(
    state: NodePolicyState, issuer: str, recipients: Mapping[Principal, SharingRecipient], kinds: tuple[str, ...],
) -> PolicyProjection:
    principals = frozenset(grant.principal for grant in state.grants)
    protected = frozenset(
        grant.principal for grant in state.grants
        if grant.principal not in recipients or not grant.supported
    )
    editable = principals - protected
    blocked: list[SharingTarget] = []
    for principal in sorted(protected, key=lambda value: (value.type, value.id)):
        if principal.issuer != issuer:
            continue
        if principal.type == PrincipalType.GROUP and principal.id.strip():
            blocked.append(GroupSharingTarget(type="group", group_id=principal.id))
        elif principal.type == PrincipalType.USER and principal in recipients:
            blocked.append(UserSharingTarget(type="user", user_id=recipients[principal].user_id))
        elif principal.type == PrincipalType.MANAGED:
            try:
                target = managed_target(principal)
            except ValueError:
                continue
            blocked.append(ManagedSharingTarget(type="managed", target=target))
    grants = project_grants(state.grants, recipients)
    payload = {
        "node": state.node.model_dump(mode="json"),
        "ownership": state.ownership.model_dump(mode="json"),
        "grants": canonical_grants(state.grants),
        "inheritance": state.inheritance,
        "managed_issuer": issuer,
        "managed_kinds": kinds,
        "recipient_bindings": sorted(
            (principal.id, recipient_key(recipients[principal]), principal in editable)
            for principal in principals if principal in recipients
        ),
    }
    revision = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return PolicyProjection(grants=grants, blocked=tuple(blocked), editable_principals=editable, revision=revision, managed_kinds=kinds)
