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
    Database,
    DatabaseSession,
    Equals,
    OneOf,
    TransactionMode,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID,
    PUBLICATION_STATE_TABLE,
)

from ..models import uses_personal_oauth
from ..personal.oauth.grants import ExpiringPersonalToken, validated_bound_grant
from ..personal.connections import Authorized, PersonalConnection, RejectPersonalAuthorization
from ..personal.tools import (
    PersonalAuthorizationRequired,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
)
from .personal_authorization_rejection_records import matching_rejection
from .personal_authorization_rejections import record_rejection
from .personal_connection_records import load_personal_connection
from .personal_refresh_records import matching_refresh
from .personal_oauth_configurations import load_personal_oauth_configuration
from .ports import CONNECTOR_DEFINITION_ADAPTER
from .schema import CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE

from .queries import query_all as _query


async def load_personal_runtime_target(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
) -> PersonalRuntimeTarget:
    target = await load_personal_runtime_binding(session, cipher, query)
    try:
        result = await _read_target(session, cipher, query, target)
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
    return result


async def load_personal_runtime_binding(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
) -> PersonalRuntimeTarget:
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


async def _read_target(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
    target: PersonalRuntimeTarget,
) -> PersonalRuntimeTarget | _RuntimeRejection | _AuthorizationRequired:
    connection = await load_personal_connection(session, cipher, query.key)
    if not isinstance(connection, PersonalConnection):
        return _RuntimeRejection.AUTHORIZATION_UNAVAILABLE
    refresh = await matching_refresh(session, cipher, connection, query.now)
    if refresh is not None:
        if refresh.status in ("preparing", "exchanging") and refresh.deadline > query.now:
            return _AuthorizationRequired("refresh_in_progress")
        return _AuthorizationRequired("refresh_blocked")
    if await matching_rejection(session, cipher, connection):
        return _AuthorizationRequired("rejected")
    if target.expires_at <= query.now:
        return _AuthorizationRequired("expired")
    return target


async def _read_binding(
    session: DatabaseSession,
    cipher: TextCipher,
    query: PersonalRuntimeAuthorizationQuery,
) -> PersonalRuntimeTarget | _RuntimeRejection:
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
    publication = await session.find_one(
        PUBLICATION_STATE_TABLE,
        _query(Equals(PUBLICATION_STATE_CONNECTOR_ID, connector_id)),
    )
    if publication is None or not publication.published or not query.group_ids:
        return _RuntimeRejection.CONNECTOR_UNAVAILABLE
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
    if permission is None:
        return _RuntimeRejection.CONNECTOR_UNAVAILABLE
    policy = configuration.policy
    grant = validated_bound_grant(
        connection.authorization, query.key, query.now, definition, policy
    )
    if not isinstance(grant.lifetime, ExpiringPersonalToken):
        return _RuntimeRejection.UNSUPPORTED_LIFETIME
    return PersonalRuntimeTarget(
        key=query.key,
        authorization_revision=connection.revision,
        configuration_revision=policy.revision,
        endpoint_url=definition.endpoint_url,
        access_token=grant.access_token,
        expires_at=grant.lifetime.expires_at,
    )


class EncryptedPersonalRuntimeAuthorizationStore:
    def __init__(self, database: Database, cipher: TextCipher) -> None:
        self._database = database
        self._cipher = cipher

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None:
        await record_rejection(self._database, self._cipher, command)

    async def resolve(
        self, query: PersonalRuntimeAuthorizationQuery
    ) -> PersonalRuntimeTarget:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            return await load_personal_runtime_target(session, self._cipher, query)
