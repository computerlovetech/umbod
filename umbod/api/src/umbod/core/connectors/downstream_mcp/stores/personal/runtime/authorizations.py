from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Literal

from pydantic import Field, ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic
from umbod.core.persistence import Database, DatabaseSession, PersistenceDecodingError, ReadSession

from ....models import ConnectorDefinitionModel, OAuthConnectorDefinition, uses_personal_oauth
from ....personal.oauth.grants import ExpiringPersonalToken, PersonalOAuthGrant, PresentPersonalRefreshToken, validated_bound_grant
from ....personal.tools.runtime_models import RenewalNeeded
from ....personal.connections import Authorized, PersonalConnection, PersonalConnectionKey, RejectPersonalAuthorization
from ....personal.tools import (
    PersonalAuthorizationRequired,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeBinding,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
)
from ..connections.authorization_rejection_records import authorization_fingerprint, matching_rejection
from ..connections.authorization_rejections import record_rejection
from .binding_policy import ProjectedPersonalBinding, UnavailablePersonalBinding
from ..connections.records import load_personal_connection
from ..connections.discovery_projection import (
    DISCOVERY_AVAILABILITY_ADAPTER,
    AvailableDiscovery,
    BlockedRefresh,
    PreparingRefresh,
    discovery_filter,
)
from ..connections.discovery_schema import PERSONAL_DISCOVERY_TABLE
from ..oauth.configurations import load_personal_oauth_configuration
from ..oauth.refresh_records import matching_refresh
from ...queries import query_all


class SavedOAuthPersonalBinding(PersonalRuntimeBinding):
    issued_at: datetime
    proactive: bool

    def renewal_due(self, now: datetime) -> bool:
        margin = min(timedelta(seconds=30), (self.inventory_expires_at - self.issued_at) / 10)
        return self.proactive and self.inventory_expires_at - now <= margin

    authorization_fence: str = Field(pattern="^[0-9a-f]{64}$", exclude=True, repr=False)


class SavedOAuthPersonalBindingPolicy:
    def __init__(self, cipher: TextCipher) -> None:
        self._cipher = cipher

    def supports(self, definition: ConnectorDefinitionModel) -> bool:
        return isinstance(definition, OAuthConnectorDefinition) and uses_personal_oauth(definition)

    async def bind(
        self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, definition: ConnectorDefinitionModel,
    ) -> PersonalRuntimeBinding:
        if not isinstance(definition, OAuthConnectorDefinition) or not uses_personal_oauth(definition):
            raise PersonalRuntimeUnavailable("Personal connector unavailable")
        try:
            result = await _read_saved_binding(session, self._cipher, query, definition)
        except PersonalRuntimeUnavailable:
            raise
        except Exception:
            raise PersonalRuntimeUnavailable("Personal authorization requires reconnect") from None
        if isinstance(result, _RuntimeRejection):
            raise PersonalRuntimeUnavailable(result.value)
        return result

    async def require_usable(
        self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, binding: PersonalRuntimeBinding,
    ) -> None:
        await _require_saved_grant_usable(session, self._cipher, query, binding)

    async def read_projected_binding(
        self, session: ReadSession, key: PersonalConnectionKey, now: datetime,
    ) -> ProjectedPersonalBinding | UnavailablePersonalBinding:
        try:
            row = await session.find_one(PERSONAL_DISCOVERY_TABLE, query_all(discovery_filter(key)))
            if row is None or (row.namespace, row.subject, row.connector_id) != (key.principal.namespace, key.principal.subject, key.connector_id):
                return UnavailablePersonalBinding()
            state = DISCOVERY_AVAILABILITY_ADAPTER.validate_json(self._cipher.decrypt(row.document))
        except (PersistenceDecodingError, ConnectorConfigurationDecryptionError, ValidationError):
            return UnavailablePersonalBinding()
        if not isinstance(state, AvailableDiscovery) or state.key != key or not state.endpoint_url:
            return UnavailablePersonalBinding()
        return ProjectedPersonalBinding(
            key=state.key,
            endpoint_url=state.endpoint_url,
            authorization_revision=state.authorization_revision,
            expected_authorization_revision=state.expected_authorization_revision,
            configuration_revision=state.configuration_revision,
            inventory_valid_from=state.issued_at,
            inventory_expires_at=state.expires_at,
            usable=(
                not state.authorization_rejected
                and state.expires_at > now
                and not isinstance(state.refresh, BlockedRefresh)
                and not (isinstance(state.refresh, PreparingRefresh) and state.refresh.deadline > now)
            ),
        )


class SavedOAuthPersonalCredentialStrategy:
    def __init__(self, database: Database, cipher: TextCipher) -> None:
        self._database = database
        self._cipher = cipher

    async def prepare(self, session: DatabaseSession, binding: PersonalRuntimeBinding) -> PersonalRuntimeTarget:
        if not isinstance(binding, SavedOAuthPersonalBinding):
            raise PersonalRuntimeUnavailable("Personal authorization unavailable")
        return await _load_saved_personal_runtime_target(session, self._cipher, binding)

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None:
        await record_rejection(self._database, self._cipher, command)


async def _load_saved_personal_runtime_target(
    session: DatabaseSession, cipher: TextCipher, binding: SavedOAuthPersonalBinding
) -> PersonalRuntimeTarget:
    try:
        connection = await load_personal_connection(session, cipher, binding.key)
        if (
            not isinstance(connection, PersonalConnection)
            or not isinstance(connection.authorization, Authorized)
            or not connection.enabled
            or connection.revision != binding.authorization_revision
            or authorization_fingerprint(connection.authorization) != binding.authorization_fence
        ):
            raise PersonalRuntimeUnavailable("Personal authorization unavailable")
        grant = PersonalOAuthGrant.model_validate_json(connection.authorization.authorization.get_secret_value())
    except PersonalRuntimeUnavailable:
        raise
    except Exception:
        raise PersonalRuntimeUnavailable("Personal authorization unavailable") from None
    return PersonalRuntimeTarget(
        key=binding.key,
        authorization_revision=binding.authorization_revision,
        configuration_revision=binding.configuration_revision,
        endpoint_url=binding.endpoint_url,
        expires_at=grant.inventory_deadline,
        access_token=grant.access_token,
    )


async def _require_saved_grant_usable(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
    binding: PersonalRuntimeBinding,
) -> None:
    try:
        result = await _read_grant_health(session, cipher, query, binding)
    except PersonalRuntimeUnavailable:
        raise
    except Exception:
        raise PersonalRuntimeUnavailable("Personal authorization unavailable") from None
    if isinstance(result, _RuntimeRejection):
        raise PersonalRuntimeUnavailable(result.value)
    if isinstance(result, _AuthorizationRequired):
        if result.reason == "expired":
            raise RenewalNeeded(
                binding, result.reason,
                diagnostic=InvocationFailureDiagnostic(
                    execution_mode="personal",
                    stage="authorization",
                    reason="authorization_expired",
                ),
            )
        if result.reason == "refresh_in_progress":
            raise RenewalNeeded(binding, result.reason)
        raise PersonalAuthorizationRequired(result.reason)


class _RuntimeRejection(Enum):
    AUTHORIZATION_UNAVAILABLE = "Personal authorization unavailable"


@dataclass(frozen=True)
class _AuthorizationRequired:
    reason: Literal["expired", "rejected", "refresh_blocked", "refresh_in_progress"]


@dataclass(frozen=True)
class _UsableGrant:
    pass


async def _read_grant_health(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
    binding: PersonalRuntimeBinding,
) -> _UsableGrant | _RuntimeRejection | _AuthorizationRequired:
    connection = await load_personal_connection(session, cipher, query.key)
    if not isinstance(connection, PersonalConnection) or connection.revision != binding.authorization_revision:
        return _RuntimeRejection.AUTHORIZATION_UNAVAILABLE
    refresh = await matching_refresh(session, cipher, connection, query.now)
    if refresh is not None:
        if refresh.status in ("preparing", "exchanging") and refresh.deadline > query.now:
            return _AuthorizationRequired("refresh_in_progress")
        return _AuthorizationRequired("refresh_blocked")
    if await matching_rejection(session, cipher, connection):
        return _AuthorizationRequired("rejected")
    if binding.inventory_expires_at <= query.now:
        return _AuthorizationRequired("expired")
    return _UsableGrant()


async def _read_saved_binding(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
    definition: OAuthConnectorDefinition,
) -> PersonalRuntimeBinding | _RuntimeRejection:
    configuration = await load_personal_oauth_configuration(session, cipher, query.key.connector_id)
    connection = await load_personal_connection(session, cipher, query.key)
    if (
        not isinstance(connection, PersonalConnection)
        or not connection.enabled
        or not isinstance(connection.authorization, Authorized)
    ):
        return _RuntimeRejection.AUTHORIZATION_UNAVAILABLE
    policy = configuration.policy
    grant = validated_bound_grant(
        connection.authorization, query.key, query.now, definition, policy
    )
    return SavedOAuthPersonalBinding(
        key=query.key,
        authorization_revision=connection.revision,
        configuration_revision=policy.revision,
        endpoint_url=definition.endpoint_url,
        inventory_expires_at=grant.inventory_deadline,
        issued_at=grant.issued_at,
        proactive=(
            isinstance(grant.lifetime, ExpiringPersonalToken)
            and isinstance(grant.refresh_token, PresentPersonalRefreshToken)
            and grant.client_mode != "dynamic_public"
        ),
        authorization_fence=authorization_fingerprint(connection.authorization),
    )
