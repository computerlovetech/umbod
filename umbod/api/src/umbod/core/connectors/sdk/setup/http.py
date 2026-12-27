from dataclasses import replace
from uuid import UUID

from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.persistence import ReadSession

from ..managed.http_authentication import (
    BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp, UnauthenticatedSdkHttp,
    SdkHttpAuthentication, SdkHttpAuthenticationError, SdkHttpAuthenticationSnapshot,
    accepts_authentication, accepts_credentials,
)
from ..managed.http_binding_store import HTTP_BINDINGS
from ..managed.http_inventory import MAX_HTTP_TARGETS
from ..managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from .models import AttentionReason, HttpTargetProposal, HttpTargetReview, ProposedAuthentication
from .ports import BindingUnavailable
from .schema import PendingHttpTarget
from .targets import SetupKind

type HttpSetupKind = SetupKind[
    HttpTargetProposal, PendingHttpTarget, HttpTargetReview, SdkHttpAuthentication, SdkHttpAuthenticationSnapshot,
]


def http_approvals(values: dict[str, SdkHttpAuthentication]) -> dict[TargetRef, SdkHttpAuthentication]:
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


def _describe(snapshot: SdkHttpAuthenticationSnapshot, item: PendingHttpTarget) -> HttpTargetReview | AttentionReason:
    for target in snapshot.targets:
        if target.target_id == item.target_id and accepts_authentication(target, item.authentication_type):
            return HttpTargetReview(
                **target.model_dump(), origin=item.origin, authentication_type=item.authentication_type, action=item.action,
            )
    return "connector_unavailable"


def _accepts(review: HttpTargetReview, credential: SdkHttpAuthentication) -> bool:
    supported = (UnauthenticatedSdkHttp, BearerSdkHttp, HeaderTokenSdkHttp, OAuth2SdkHttp)
    return isinstance(credential, supported) and accepts_credentials(review, credential)


def http_setup(store: DatabaseSdkHttpAuthenticationStore) -> HttpSetupKind:
    async def read(session: ReadSession, connector_id: UUID) -> SdkHttpAuthenticationSnapshot:
        try:
            return await store.read_in_session(session, connector_id)
        except SdkHttpAuthenticationError:
            raise BindingUnavailable() from None

    return SetupKind(
        HTTP_DECLARATIONS.kind, HttpTargetProposal, PendingHttpTarget, HttpTargetReview, MAX_HTTP_TARGETS,
        _normalize, _proposal, _capture, _describe, _accepts, HTTP_BINDINGS.generation, read, store.reviewed_changes,
    )
