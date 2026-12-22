from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Any

from fastapi import Depends
from pydantic_core import ErrorDetails
from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.connectors.portable.managed.http_revision import ApplyPortableRevision, RevisionDependencies
from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationError
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.managed.inventory_registry import MANAGED_TARGETS
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReviewReport
from umbod.core.connectors.portable.managed.target_binding_store import BindingChange
from umbod.core.connectors.portable.managed.target_inventory import InventoryKind
from umbod.core.connectors.portable.setup import http_approvals
from umbod.core.connectors.portable.setup.interfaces import TargetInterfaces
from umbod.core.connectors.portable.setup.models import BindingInput, HttpTargetReview
from umbod.core.connectors.portable.setup.ports import IdentifiedTarget

from umbod.proxies import Model

from umbod.core.connectors.portable.managed.factory import create_target_readiness
from umbod.core.connectors.portable.managed.readiness_ports import TargetSnapshot
from umbod.core.connectors.portable.managed.target_readiness import TargetReadiness, TargetReport

from . import http_models as http
from .dependencies import PortableCatalogDatabase, PortableHttpAuthenticationAccess


TargetInspection = http.HttpInspection
TargetChanges = http.HttpChanges
TargetUpdates = http.HttpUpdates


def get_target_readiness(database: PortableCatalogDatabase, authentication: PortableHttpAuthenticationAccess) -> TargetReadiness:
    return create_target_readiness(database, authentication)


TargetReadinessAccess = Annotated[TargetReadiness, Depends(get_target_readiness)]


def inspect_targets(report: TargetReport) -> TargetInspection:
    return TARGETS.project(TargetInspection, lambda entry: entry.inspect(report.snapshots[entry.key.kind]))


type TargetWriter = Callable[[TargetUpdates], tuple[BindingChange, ...]]


def get_target_writer(authentication: PortableHttpAuthenticationAccess) -> TargetWriter:
    return lambda body: (authentication.changes(body.http_targets, body.expected_http_versions),)


TargetWriterAccess = Annotated[TargetWriter, Depends(get_target_writer)]


TargetReviewFields = http.HttpReview
TargetDependencies = http.HttpDependencies


@dataclass(frozen=True, slots=True)
class TargetError[E: Exception]:
    exception: type[E]
    response: Callable[[E], tuple[int, str]]


@dataclass(frozen=True, slots=True)
class RestTarget:
    key: InventoryKind[Any]
    review: type[IdentifiedTarget]
    field: str
    inspect: Callable[[TargetSnapshot], Model]
    error: TargetError[Any]
    maximum_bytes: int
    approvals: Callable[["TargetApproval"], Mapping[TargetRef, BindingInput]]
    replacement_size: Callable[["TargetReplacements"], int]
    apply: Callable[["TargetReplacements", ApplyPortableRevision], ApplyPortableRevision]
    dependencies: Callable[[PortableRevisionReviewReport[RevisionDependencies]], Model]
    locations: Callable[[list[ErrorDetails], set[str]], set[tuple[str, ...]]]


class TargetApproval(http.HttpApproval):
    def bindings(self) -> dict[TargetRef, BindingInput]:
        bindings: dict[TargetRef, BindingInput] = {}
        for entry in TARGETS.entries:
            for ref, binding in entry.approvals(self).items():
                if ref.kind != entry.key.kind:
                    raise ValueError("Invalid approval kind")
                bindings[ref] = binding
        return bindings


class TargetReplacements(http.HttpReplacements):
    def replacement_bytes(self) -> int:
        return sum(entry.replacement_size(self) for entry in TARGETS.entries)

    def with_replacements(self, command: ApplyPortableRevision, review_id: str) -> ApplyPortableRevision:
        result = replace(command, review_id=review_id)
        for entry in TARGETS.entries:
            result = entry.apply(self, result)
        return result


def dependencies(report: PortableRevisionReviewReport[RevisionDependencies]) -> TargetDependencies:
    return TARGETS.project(TargetDependencies, lambda entry: entry.dependencies(report))


TARGETS = TargetInterfaces(MANAGED_TARGETS, (
    RestTarget(
        key=HTTP_INVENTORY, review=HttpTargetReview, field="http_targets", inspect=http.inspection,
        error=TargetError(PortableHttpAuthenticationError, http.authentication_error), maximum_bytes=http.MAX_HTTP_BYTES,
        approvals=lambda approval: http_approvals(approval.http_targets), replacement_size=http.HttpReplacements.http_bytes,
        apply=http.HttpReplacements.apply_http, dependencies=http.dependencies, locations=http.error_locations,
    ),
))
MAX_TARGET_BYTES = sum(entry.maximum_bytes for entry in TARGETS.entries)


def target_error(targets: TargetInterfaces[RestTarget], error: Exception) -> tuple[int, str]:
    for entry in targets.entries:
        if isinstance(error, entry.error.exception):
            return entry.error.response(error)
    raise ValueError("Unsupported target error")
