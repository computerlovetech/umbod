from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from json import dumps
from uuid import UUID

from pydantic import JsonValue
from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS

from ..validation import http_operations_digest, json_snapshot
from .http_authentication import (
    PortableHttpAuthentication, PortableHttpAuthenticationSnapshot, PortableHttpAuthenticationType,
    VersionedPortableHttpAuthentication, accepts_credentials, accepts_metadata,
)
from .http_inventory import ManagedHttpTargetDeclaration
from .revision_inspection import CheckedRevisionPair
from .target_revision import BindingAction, BindingPlan, TargetRevisionPolicy


class RevisionTarget(ManagedHttpTargetDeclaration):
    action: BindingAction
    origin: str | None
    authentication_type: PortableHttpAuthenticationType | None
    token_endpoint: str | None
    approved_scopes: list[str]


@dataclass(frozen=True, slots=True)
class OperationRequest:
    method: str
    target: str
    path: str


@dataclass(frozen=True, slots=True)
class OperationChange:
    name: str
    before: OperationRequest | None
    after: OperationRequest | None


@dataclass(frozen=True, slots=True)
class NoRevisionDependencies:
    pass


@dataclass(frozen=True, slots=True)
class RevisionDependencies:
    review_id: str
    raw_http: bool
    operations: tuple[OperationChange, ...]
    targets: tuple[RevisionTarget, ...]


type HttpBindingPlan = BindingPlan[ManagedHttpTargetDeclaration, PortableHttpAuthentication]


def _can_retain(
    before: ManagedHttpTargetDeclaration, after: ManagedHttpTargetDeclaration, binding: VersionedPortableHttpAuthentication,
) -> bool:
    return before.token_headers == after.token_headers and binding.available and accepts_metadata(after, binding.authentication)


HTTP_REVISION = TargetRevisionPolicy[
    ManagedHttpTargetDeclaration, VersionedPortableHttpAuthentication, PortableHttpAuthentication
](HTTP_DECLARATIONS.kind, _can_retain, accepts_credentials)


def _request(operation: dict[str, JsonValue]) -> OperationRequest:
    path = operation["path"]
    if not isinstance(path, list):
        raise ValueError("Invalid validated HTTP operation path")
    return OperationRequest(str(operation["method"]), str(operation["target"]), "/" + "/".join(map(str, path)))


def _operation_changes(pair: CheckedRevisionPair) -> tuple[OperationChange, ...]:
    before = pair.baseline.manifest.http_operations
    after = pair.candidate.manifest.http_operations
    return tuple(
        OperationChange(name, _request(before[name]) if name in before else None, _request(after[name]) if name in after else None)
        for name in sorted(before.keys() | after.keys())
        if name not in before or name not in after or json_snapshot(before[name]) != json_snapshot(after[name])
    )


def _target_changes(previous: PortableHttpAuthenticationSnapshot, plan: HttpBindingPlan) -> tuple[RevisionTarget, ...]:
    changes: list[RevisionTarget] = []
    for change in plan.changes:
        entry = previous.configured.get(change.ref.target_id)
        approved = entry.authentication if entry and entry.available else None
        changes.append(RevisionTarget(
            **change.declaration.model_dump(),
            action=change.action,
            origin=approved.origin if approved else None,
            authentication_type=approved.authentication_type if approved else None,
            token_endpoint=approved.token_endpoint if approved else None,
            approved_scopes=approved.scopes if approved else [],
        ))
    return tuple(changes)


@dataclass(frozen=True, slots=True)
class HttpRevisionPlan:
    bindings: HttpBindingPlan
    review: RevisionDependencies | NoRevisionDependencies

    @property
    def review_id(self) -> str:
        return self.review.review_id if isinstance(self.review, RevisionDependencies) else ""


def plan_http_revision(
    pair: CheckedRevisionPair, previous: PortableHttpAuthenticationSnapshot, targets: tuple[ManagedHttpTargetDeclaration, ...],
    connector_id: UUID, configuration_generation: UUID, publication_revision: int, binding_generations: Mapping[str, str],
) -> HttpRevisionPlan:
    plan = HTTP_REVISION.plan(previous.targets, targets, previous.configured)
    if not plan.changes:
        return HttpRevisionPlan(plan, NoRevisionDependencies())
    candidate = pair.candidate.revision.receipt
    bindings = {
        key: (str(entry.version), entry.available, entry.authentication.model_dump(mode="json"))
        for key, entry in previous.configured.items()
    }
    evidence = (
        str(connector_id), str(previous.active_revision_id), previous.pin.revision.source_sha256,
        str(candidate.revision_id), candidate.source_sha256, pair.profile_id, str(configuration_generation),
        publication_revision, bindings, binding_generations, [target.model_dump() for target in targets],
        http_operations_digest(pair.candidate.manifest.http_operations),
    )
    review_id = sha256(dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    review = RevisionDependencies(
        review_id, bool(targets and not pair.candidate.manifest.http_operations),
        _operation_changes(pair), _target_changes(previous, plan),
    )
    return HttpRevisionPlan(plan, review)
