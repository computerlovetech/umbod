from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from umbod.core.connectors.portable.managed.http_revision import RevisionDependencies
from umbod.core.connectors.portable.managed.inventory_registry import MANAGED_TARGETS
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReviewReport
from umbod.core.connectors.portable.managed.target_inventory import InventoryKind
from umbod.core.connectors.portable.setup.inspection import PortableSetupSnapshot
from umbod.core.connectors.portable.setup.interfaces import TargetInterfaces
from umbod.core.connectors.portable.setup.models import HttpTargetReview, TargetProposal
from umbod.core.connectors.portable.setup.ports import IdentifiedTarget
from umbod.proxies import Model

from . import portable_http as http


TargetConfiguration = http.HttpConfiguration
TargetInspection = http.HttpInspection
TargetComparison = http.HttpComparison
TargetSubmission = http.HttpSubmission
TargetReviewFields = http.HttpReviewFields


@dataclass(frozen=True, slots=True)
class McpTarget:
    key: InventoryKind[Any]
    review: type[IdentifiedTarget]
    field: str
    proposals: Callable[[TargetConfiguration], tuple[TargetProposal, ...]]
    inspect: Callable[[PortableSetupSnapshot], Model]
    compare: Callable[[PortableRevisionReviewReport[RevisionDependencies]], Model]
    submission_fields: tuple[str, ...]
    submission: Callable[[TargetInspection, TargetSubmission], str]
    label: str
    prepare: str


TARGETS = TargetInterfaces(MANAGED_TARGETS, (
    McpTarget(
        key=HTTP_INVENTORY, review=HttpTargetReview, field="http_targets", proposals=http.proposals,
        inspect=http.inspect_targets, compare=http.compare, submission=http.submission, submission_fields=("http_targets", "eligible_target_ids"), label="HTTP",
        prepare=http.PREPARE,
    ),
))


def target_proposals(configuration: TargetConfiguration) -> tuple[TargetProposal, ...]:
    return tuple(item for entry in TARGETS.entries for item in entry.proposals(configuration))


TARGET_LABELS = " or ".join(entry.label for entry in TARGETS.entries)
REVISION_GUIDANCE = (
    "For review_required, present review_url unchanged. Only a signed-in administrator can review and apply there. "
    "Never request credentials. Check read_portable_revision_status afterward; continue only if the requested candidate is active."
)


def inspect_targets(snapshot: PortableSetupSnapshot) -> TargetInspection:
    TARGETS.inventory.require_complete(snapshot.targets)
    return TARGETS.project(TargetInspection, lambda entry: entry.inspect(snapshot))


def compare_targets(report: PortableRevisionReviewReport[RevisionDependencies]) -> TargetComparison:
    return TARGETS.project(TargetComparison, lambda entry: entry.compare(report))
