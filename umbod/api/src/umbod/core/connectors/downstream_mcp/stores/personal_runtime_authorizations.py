from dataclasses import dataclass
from enum import Enum
from typing import Literal

from umbod.core.configuration.persistence import TextCipher
from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic
from umbod.core.permissions.stores.schema import (
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID,
    CONNECTOR_PERMISSION_TABLE,
)
from umbod.core.persistence import (
    AllOf,
    DatabaseSession,
    Equals,
    OneOf,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID,
    PUBLICATION_STATE_TABLE,
)

from ..models import uses_personal_oauth
from ..personal.oauth.grants import ExpiringPersonalToken, PersonalOAuthGrant, validated_bound_grant
from ..personal.connections import Authorized, PersonalConnection
from ..personal.tools import (
    PersonalAuthorizationRequired,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeBinding,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
)
from .personal_authorization_rejection_records import authorization_fingerprint, matching_rejection
from .personal_connection_records import load_personal_connection
from .personal_refresh_records import matching_refresh
from .personal_oauth_configurations import load_personal_oauth_configuration
from .ports import CONNECTOR_DEFINITION_ADAPTER
from .schema import CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE

from .queries import query_all as _query


async def load_saved_personal_runtime_target(
    session: DatabaseSession, cipher: TextCipher, binding: PersonalRuntimeBinding
) -> PersonalRuntimeTarget:
    try:
        connection = await load_personal_connection(session, cipher, binding.key)
        if (
            not isinstance(connection, PersonalConnection)
            or not isinstance(connection.authorization, Authorized)
            or not connection.enabled
            or connection.revision != binding.authorization_revision
            or authorization_fingerprint(connection.authorization) != binding.credential_digest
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
        expires_at=binding.expires_at,
        access_token=grant.access_token,
    )


async def require_personal_runtime_grant_usable(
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
            raise PersonalAuthorizationRequired(
                result.reason,
                diagnostic=InvocationFailureDiagnostic(
                    execution_mode="personal",
                    stage="authorization",
                    reason="authorization_expired",
                ),
            )
        raise PersonalAuthorizationRequired(result.reason)


async def load_personal_runtime_binding(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
) -> PersonalRuntimeBinding:
    try:
        result = await _read_binding(session, cipher, query)
    except PersonalRuntimeUnavailable:
        raise
    except Exception:
        raise PersonalRuntimeUnavailable(
            "Personal authorization requires reconnect"
        ) from None
    if isinstance(result, _RuntimeRejection):
        raise PersonalRuntimeUnavailable(result.value)
    return result


class _RuntimeRejection(Enum):
    CONNECTOR_UNAVAILABLE = "Personal connector unavailable"
    AUTHORIZATION_UNAVAILABLE = "Personal authorization unavailable"
    UNSUPPORTED_LIFETIME = "Personal authorization has unsupported lifetime"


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
    if binding.expires_at <= query.now:
        return _AuthorizationRequired("expired")
    return _UsableGrant()


async def _read_binding(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
) -> PersonalRuntimeBinding | _RuntimeRejection:
    connector_id = query.key.connector_id
    definition_row = await session.find_one(
        CONNECTOR_DEFINITION_TABLE,
        _query(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, connector_id)),
    )
    if definition_row is None:
        return _RuntimeRejection.CONNECTOR_UNAVAILABLE
    definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(definition_row.document)
    if definition.connector_id != connector_id or not uses_personal_oauth(definition):
        return _RuntimeRejection.CONNECTOR_UNAVAILABLE
    configuration = await load_personal_oauth_configuration(
        session, cipher, connector_id
    )
    connection = await load_personal_connection(session, cipher, query.key)
    if (
        not isinstance(connection, PersonalConnection)
        or not connection.enabled
        or not isinstance(connection.authorization, Authorized)
    ):
        return _RuntimeRejection.AUTHORIZATION_UNAVAILABLE
    if not await _has_connector_permission(session, query):
        return _RuntimeRejection.CONNECTOR_UNAVAILABLE
    policy = configuration.policy
    grant = validated_bound_grant(
        connection.authorization, query.key, query.now, definition, policy
    )
    if not isinstance(grant.lifetime, ExpiringPersonalToken):
        return _RuntimeRejection.UNSUPPORTED_LIFETIME
    return PersonalRuntimeBinding(
        key=query.key,
        authorization_revision=connection.revision,
        configuration_revision=policy.revision,
        endpoint_url=definition.endpoint_url,
        expires_at=grant.lifetime.expires_at,
        credential_digest=authorization_fingerprint(connection.authorization),
    )


async def _has_connector_permission(session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery) -> bool:
    connector_id = query.key.connector_id
    publication = await session.find_one(
        PUBLICATION_STATE_TABLE,
        _query(Equals(PUBLICATION_STATE_CONNECTOR_ID, connector_id)),
    )
    if publication is None or not publication.published or not query.group_ids:
        return False
    permission = await session.find_one(
        CONNECTOR_PERMISSION_TABLE,
        _query(
            AllOf(
                (
                    Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, connector_id),
                    OneOf(CONNECTOR_PERMISSION_GROUP_ID, query.group_ids),
                )
            )
        ),
    )
    return permission is not None
