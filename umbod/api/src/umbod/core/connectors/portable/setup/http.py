from dataclasses import replace
from uuid import UUID

from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.persistence import DatabaseSession, ReadSession

from ..managed.http_authentication import (
    BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp, UnauthenticatedPortableHttp,
    PortableHttpAuthentication, PortableHttpAuthenticationError, PortableHttpAuthenticationSnapshot,
    accepts_authentication, accepts_credentials,
)
from ..managed.http_binding_store import HTTP_BINDINGS
from ..managed.http_inventory import MAX_HTTP_TARGETS, ManagedHttpTargetDeclaration
from ..managed.schema import ManagedTargetKey
from .models import AttentionReason, HttpTargetProposal, HttpTargetReview, ProposedAuthentication
from .ports import BindingUnavailable, SetupBindings
from .schema import PendingHttpTarget
from .targets import SetupKind

type HttpBindings = SetupBindings[PortableHttpAuthenticationSnapshot, PortableHttpAuthentication, ManagedHttpTargetDeclaration]
type HttpSetupKind = SetupKind[
    HttpTargetProposal, PendingHttpTarget, HttpTargetReview, PortableHttpAuthentication, PortableHttpAuthenticationSnapshot,
]


def http_approvals(values: dict[str, PortableHttpAuthentication]) -> dict[TargetRef, PortableHttpAuthentication]:
    return {TargetRef(HTTP_DECLARATIONS.kind, name): value for name, value in values.items()}


def _proposal(target: HttpTargetProposal) -> ProposedAuthentication:
    return ProposedAuthentication(origin=target.origin, authentication_type=target.authentication_type)


def _normalize(item: HttpTargetProposal) -> HttpTargetProposal:
    return replace(item, origin=_proposal(item).origin)


def _capture(item: HttpTargetProposal, generation: str) -> PendingHttpTarget:
    return PendingHttpTarget(
        target_id=item.target_id, origin=item.origin, authentication_type=item.authentication_type,
        action=item.action, generation=generation,
    )


def _describe(snapshot: PortableHttpAuthenticationSnapshot, item: PendingHttpTarget) -> HttpTargetReview | AttentionReason:
    for target in snapshot.targets:
        if target.target_id == item.target_id and accepts_authentication(target, item.authentication_type):
            return HttpTargetReview(
                **target.model_dump(), origin=item.origin, authentication_type=item.authentication_type, action=item.action,
            )
    return "connector_unavailable"


def _accepts(review: HttpTargetReview, credential: PortableHttpAuthentication) -> bool:
    supported = (UnauthenticatedPortableHttp, BearerPortableHttp, HeaderTokenPortableHttp, OAuth2PortableHttp)
    return isinstance(credential, supported) and accepts_credentials(review, credential)


def http_setup(store: HttpBindings) -> HttpSetupKind:
    async def read(session: ReadSession, connector_id: UUID) -> PortableHttpAuthenticationSnapshot:
        try:
            return await store.read_in_session(session, connector_id)
        except PortableHttpAuthenticationError:
            raise BindingUnavailable() from None

    async def install(
        session: DatabaseSession, key: ManagedTargetKey, credential: PortableHttpAuthentication, review: HttpTargetReview,
    ) -> UUID:
        try:
            return await store.save_in_session(session, key, credential, review)
        except PortableHttpAuthenticationError:
            raise BindingUnavailable() from None

    return SetupKind(
        HTTP_DECLARATIONS.kind, HttpTargetProposal, PendingHttpTarget, HttpTargetReview, MAX_HTTP_TARGETS,
        _normalize, _proposal, _capture, _describe, _accepts, HTTP_BINDINGS.generation, read, install,
    )
