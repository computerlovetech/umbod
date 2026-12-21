from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Literal

from pydantic import MISSING

from umbod.core.administrator.human_interaction import (
    Blocked, Fresh, HumanInteractionService, Mechanism, Recovered, Requirement, Started,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.hints import discover_personal_hint
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupResult, DownstreamSetupService, PrepareDownstreamSetup, PreparePersonalReplacement,
)
from umbod.core.connectors.downstream_mcp.setup_identity import SetupActor, SetupOwner
from umbod.core.connectors.native.setup import NativePending, NativeReady, NativeSetupService
from umbod.core.connectors.portable.drafts import DraftAuthorRequired
from umbod.core.connectors.portable.setup import PortableSetupService, PrepareSetup, SetupFailure, SetupResult
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.review_descriptors import PERSONAL_OAUTH
from umbod.mcp.elicitation.protocol import ConfirmationCall, ConfirmationUnavailable

from .administrator.review_delivery import ReviewDelivery, ReviewPresentation
from .portable_targets import target_proposals
from .connector_setup_contracts import ConfigureDownstreamMcp, ConfigureNative, PrepareDownstreamMcp, PreparePortableHttp, ReadSetup, SetupStatusInput


type ConnectorSetupResult = SetupResult | DownstreamSetupResult | NativePending | NativeReady


def downstream_command(request: PrepareDownstreamMcp | ConfigureDownstreamMcp) -> PrepareDownstreamSetup:
    configuration = request.configuration
    prefill = request.configuration.personal_oauth if isinstance(request, PrepareDownstreamMcp) else MISSING
    return PrepareDownstreamSetup(
        endpoint_url=configuration.endpoint_url, display_name=configuration.display_name, idempotency_key=request.idempotency_key,
        capability_description=configuration.capability_description, tool_name_prefix=configuration.tool_name_prefix,
        public_path=configuration.public_path, authentication=configuration.authentication,
        credential_action=request.configuration.credential_action if isinstance(request, ConfigureDownstreamMcp) else "preserve",
        connector_id=request.connector.connector_id if isinstance(request, ConfigureDownstreamMcp) else "",
        expected_revision=request.expected_revision if isinstance(request, ConfigureDownstreamMcp) else "",
        personal_oauth=None if prefill is MISSING else prefill,
    )


@dataclass(frozen=True, slots=True)
class PersonalReviewContext:
    owner: SetupOwner
    presentation: ReviewPresentation

    @classmethod
    def current(cls, delivery: ReviewDelivery, tool_name: Literal["admin_apply", "admin_inspect"]) -> "PersonalReviewContext | None":
        try:
            call = ConfirmationCall.current()
            if call.method != "tools/call" or call.tool_name != tool_name or call.is_continuation():
                return None
            author = delivery.require_author().author
            client_id = delivery.client_id(call.context)
        except (ConfirmationUnavailable, DraftAuthorRequired, RuntimeError):
            return None
        if not client_id.strip():
            return None
        actor = SetupActor(workspace_origin=delivery.workspace_origin, issuer=author.issuer, subject=author.subject)
        return cls(
            SetupOwner(actor=actor, client_id=client_id),
            ReviewPresentation(delivery, PERSONAL_OAUTH, call.context, lambda: False),
        )


@dataclass(frozen=True, slots=True)
class PersonalReview:
    downstream: DownstreamSetupService
    command: PrepareDownstreamSetup | PreparePersonalReplacement
    context: PersonalReviewContext
    enabled: bool
    require_public_ip: bool

    async def recover(self) -> Recovered[DownstreamSetupResult | Blocked] | Fresh:
        result = await self.downstream.recover_personal(self.command, owner=self.context.owner)
        if isinstance(result, Fresh):
            return result if self.enabled else Recovered(Blocked())
        return Recovered(result)

    async def start(self, mechanism: Mechanism) -> DownstreamSetupResult:
        return await self.downstream.prepare_personal(
            self.command, owner=self.context.owner, mechanism=mechanism.value,
            discover=partial(discover_personal_hint, require_public_ip=self.require_public_ip),
        )

    async def begin(self, interactions: HumanInteractionService) -> DownstreamSetupResult | Blocked:
        decision = await interactions.begin(Requirement.CONFIGURATION, self, self.context.presentation)
        return decision.value if isinstance(decision, (Recovered, Started)) else Blocked()


@dataclass(frozen=True)
class ConnectorSetupOperations:
    native: NativeSetupService
    portable: PortableSetupService
    downstream: DownstreamSetupService
    portable_access: Callable[[], Awaitable[bool]]

    async def prepare(self, request: PreparePortableHttp | ConfigureNative | PrepareDownstreamMcp | ConfigureDownstreamMcp) -> ConnectorSetupResult:
        if isinstance(request, ConfigureNative):
            return await self.native.prepare(
                request.connector.connector_id, request.expected_revision, request.configuration.settings, request.idempotency_key,
            )
        if isinstance(request, (PrepareDownstreamMcp, ConfigureDownstreamMcp)):
            return await self.downstream.prepare(downstream_command(request))
        if not await self.portable_access():
            return SetupFailure("not_found")
        return await self.portable.prepare(PrepareSetup(
            connector_id=managed_id_from_permission_id(request.connector.connector_id), expected_active_revision_id=request.expected_revision,
            targets=target_proposals(request.configuration),
            idempotency_key=request.idempotency_key, configuration=request.configuration.settings,
        ))

    async def status(self, request: SetupStatusInput, *, caller: PersonalReviewContext | Literal["unbound"]) -> ConnectorSetupResult:
        owner = None if caller == "unbound" else caller.owner
        if isinstance(request, ReadSetup):
            result = await self.downstream.status_by_id(request.setup_id, owner=owner)
        else:
            result = await self.downstream.status_by_key(request.idempotency_key, owner=owner)
        if not isinstance(result, SetupFailure) or result.code != "not_found":
            return result
        if isinstance(request, ReadSetup):
            result = await self.native.status_by_id(request.setup_id)
        else:
            result = await self.native.status_by_key(request.idempotency_key)
        if not isinstance(result, SetupFailure) or result.code != "not_found":
            return result
        if not await self.portable_access():
            return SetupFailure("not_found")
        if isinstance(request, ReadSetup):
            return await self.portable.receipt_by_id(request.setup_id)
        return await self.portable.status_by_key(request.idempotency_key)
