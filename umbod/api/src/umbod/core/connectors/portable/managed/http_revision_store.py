from dataclasses import dataclass, field
from uuid import UUID

from umbod.core.persistence import DatabaseSession, ReadSession

from .http_authentication import (
    PortableHttpAuthentication, PortableHttpAuthenticationError, PortableHttpAuthenticationSnapshot,
    PortableHttpAuthorizationUnavailable,
)
from .http_authentication_store import DatabasePortableHttpAuthenticationStore
from .http_binding_store import HTTP_BINDINGS, emit_provider_change
from .http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from .http_revision import HTTP_REVISION, ApplyPortableRevision, RevisionDependencies, review_http_revision
from .inventory_registry import MANAGED_TARGETS
from .revision_registry import RevisionStrategies, RevisionTargetStrategy
from .pinned_source import PinnedTargets
from .revision_strategy import InvalidReplacements, RevisionContext, TargetRevisionPlan, TargetRevisionUnavailable
from .target_inventory import TargetInventory


def revision_targets(
    store: DatabasePortableHttpAuthenticationStore,
) -> RevisionStrategies[ApplyPortableRevision, RevisionDependencies, RevisionDependencies]:
    return RevisionStrategies(
        MANAGED_TARGETS, (RevisionTargetStrategy(HTTP_INVENTORY, HttpRevisionStrategy(store)),),
        lambda _review_id, parts: parts[0],
    )


@dataclass(frozen=True, slots=True)
class HttpRevisionStrategy:
    store: DatabasePortableHttpAuthenticationStore

    async def read(self, session: ReadSession, connector_id: UUID, scope: PinnedTargets) -> HttpRevisionEvidence:
        try:
            previous = await self.store.read_for_scope(session, connector_id, scope)
        except (PortableHttpAuthorizationUnavailable, PortableHttpAuthenticationError):
            raise TargetRevisionUnavailable() from None
        generations = await HTTP_BINDINGS.revision_generations(session, connector_id, scope.pin.revision.revision_id)
        return HttpRevisionEvidence(self.store, previous, generations)


@dataclass(frozen=True, slots=True)
class HttpRevisionEvidence:
    store: DatabasePortableHttpAuthenticationStore = field(compare=False, repr=False)
    previous: PortableHttpAuthenticationSnapshot
    generations: dict[str, str]

    def matches(self, targets: TargetInventory) -> bool:
        return targets.for_kind(HTTP_INVENTORY).declarations == self.previous.targets

    def plan(self, context: RevisionContext) -> TargetRevisionPlan[ApplyPortableRevision, RevisionDependencies]:
        targets = context.targets.for_kind(HTTP_INVENTORY).declarations
        bindings = HTTP_REVISION.plan(self.previous.targets, targets, self.previous.configured)
        review = review_http_revision(context, self.previous, targets, self.generations, bindings)

        def prepare(command: ApplyPortableRevision) -> HttpRevisionWrite | InvalidReplacements:
            replacements = dict(command.http_authentication)
            if not bindings.accepts(replacements):
                return InvalidReplacements()
            return HttpRevisionWrite(
                self.store, context.connector_id, self.previous, context.pair.candidate.revision.receipt.revision_id,
                targets, replacements,
            )

        review_id = review.review_id if isinstance(review, RevisionDependencies) else ""
        return TargetRevisionPlan(review_id, review, prepare)


@dataclass(frozen=True, slots=True)
class HttpRevisionWrite:
    store: DatabasePortableHttpAuthenticationStore
    connector_id: UUID
    previous: PortableHttpAuthenticationSnapshot
    candidate_revision_id: UUID
    targets: tuple[ManagedHttpTargetDeclaration, ...]
    replacements: dict[str, PortableHttpAuthentication] = field(repr=False)

    async def replace(self, session: DatabaseSession) -> None:
        try:
            await self.store.replace_in_session(
                session, self.connector_id, self.previous, self.candidate_revision_id, self.targets, self.replacements,
            )
        except (PortableHttpAuthorizationUnavailable, PortableHttpAuthenticationError):
            raise TargetRevisionUnavailable() from None

    async def emit_provider_changes(self, session: DatabaseSession) -> None:
        retained = {target.target_id for target in self.targets}
        await emit_provider_change(
            session, self.connector_id,
            providers=((key, value.authentication_type) for key, value in self.replacements.items()),
            revoked=tuple(sorted(self.previous.configured.keys() - retained)),
        )
