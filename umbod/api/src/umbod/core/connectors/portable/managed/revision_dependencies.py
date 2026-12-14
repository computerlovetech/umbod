from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from json import dumps
from typing import Literal
from uuid import UUID

from pydantic import JsonValue

from ..validation import http_operations_digest, json_snapshot
from .http_authentication import (
    PortableHttpAuthentication, PortableHttpAuthenticationSnapshot, PortableHttpAuthenticationType,
    accepts_credentials, accepts_metadata,
)
from .models import ManagedHttpTargetDeclaration
from .revision_inspection import CheckedRevisionPair


class RevisionTarget(ManagedHttpTargetDeclaration):
    action: Literal["retain", "configure", "remove"]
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


def required_replacements(
    previous: PortableHttpAuthenticationSnapshot, targets: tuple[ManagedHttpTargetDeclaration, ...],
) -> frozenset[str]:
    mappings = {target.target_id: target.token_headers for target in previous.targets}
    return frozenset(
        target.target_id for target in targets
        if mappings.get(target.target_id) != target.token_headers
        or target.target_id not in previous.configured or not previous.configured[target.target_id].available
        or not accepts_metadata(target, previous.configured[target.target_id].authentication)
    )


def accepts_replacements(
    review: RevisionDependencies | NoRevisionDependencies, replacements: Mapping[str, PortableHttpAuthentication],
) -> bool:
    if isinstance(review, NoRevisionDependencies):
        return not replacements
    required = {target.target_id: target for target in review.targets if target.action == "configure"}
    return required.keys() == replacements.keys() and all(
        accepts_credentials(target, replacements[key]) for key, target in required.items()
    )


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


def _target_changes(
    previous: PortableHttpAuthenticationSnapshot, targets: tuple[ManagedHttpTargetDeclaration, ...],
) -> tuple[RevisionTarget, ...]:
    before = {target.target_id: target for target in previous.targets}
    after = {target.target_id: target for target in targets}
    configure = required_replacements(previous, targets)
    changes: list[RevisionTarget] = []
    for key, target in sorted((before | after).items()):
        entry = previous.configured.get(key)
        approved = entry.authentication if entry and entry.available else None
        changes.append(RevisionTarget(
            **target.model_dump(),
            action="remove" if key not in after else "configure" if key in configure else "retain",
            origin=approved.origin if approved else None,
            authentication_type=approved.authentication_type if approved else None,
            token_endpoint=approved.token_endpoint if approved else None,
            approved_scopes=approved.scopes if approved else [],
        ))
    return tuple(changes)


def reconcile_dependencies(
    pair: CheckedRevisionPair, previous: PortableHttpAuthenticationSnapshot, targets: tuple[ManagedHttpTargetDeclaration, ...],
    connector_id: UUID, configuration_generation: UUID, publication_revision: int, binding_generations: Mapping[str, str],
) -> RevisionDependencies | NoRevisionDependencies:
    if not previous.targets and not targets:
        return NoRevisionDependencies()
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
    return RevisionDependencies(
        review_id, bool(targets and not pair.candidate.manifest.http_operations),
        _operation_changes(pair), _target_changes(previous, targets),
    )
