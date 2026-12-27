from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Any

from fastapi import Depends
from pydantic_core import ErrorDetails
from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationError
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.sdk.managed.inventory_registry import MANAGED_TARGETS
from umbod.core.connectors.sdk.managed.revision_review import SdkRevisionReviewReport
from umbod.core.connectors.sdk.managed.target_inventory import InventoryKind
from umbod.core.connectors.sdk.setup import http_approvals
from umbod.core.connectors.sdk.setup.interfaces import TargetInterfaces
from umbod.core.connectors.sdk.setup.models import BindingInput, HttpTargetReview
from umbod.core.connectors.sdk.setup.ports import IdentifiedTarget

from umbod.proxies import Model

from umbod.core.connectors.sdk.managed.factory import create_target_readiness
from umbod.core.connectors.sdk.managed.readiness_ports import TargetSnapshot
from umbod.core.connectors.sdk.managed.target_readiness import TargetReadiness, TargetReport

from . import http_models as http
from .dependencies import SdkCatalogDatabase, SdkHttpAuthenticationAccess


TargetInspection = http.HttpInspection
TargetChanges = http.HttpChanges


def get_target_readiness(database: SdkCatalogDatabase, authentication: SdkHttpAuthenticationAccess) -> TargetReadiness:
    return create_target_readiness(database, authentication)


TargetReadinessAccess = Annotated[TargetReadiness, Depends(get_target_readiness)]


def inspect_targets(report: TargetReport) -> TargetInspection:
    return TARGETS.project(TargetInspection, lambda entry: entry.inspect(report.snapshots[entry.key.kind]))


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
    apply: Callable[["TargetReplacements", ApplySdkRevision], ApplySdkRevision]
    dependencies: Callable[[SdkRevisionReviewReport[RevisionDependencies]], Model]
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

    def with_replacements(self, command: ApplySdkRevision, review_id: str) -> ApplySdkRevision:
        result = replace(command, review_id=review_id)
        for entry in TARGETS.entries:
            result = entry.apply(self, result)
        return result


def dependencies(report: SdkRevisionReviewReport[RevisionDependencies]) -> TargetDependencies:
    return TARGETS.project(TargetDependencies, lambda entry: entry.dependencies(report))


TARGETS = TargetInterfaces(MANAGED_TARGETS, (
    RestTarget(
        key=HTTP_INVENTORY, review=HttpTargetReview, field="http_targets", inspect=http.inspection,
        error=TargetError(SdkHttpAuthenticationError, http.authentication_error), maximum_bytes=http.MAX_HTTP_BYTES,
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
