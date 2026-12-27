from umbod.core.permissions.stores.schema import (
    CONNECTOR_PERMISSION_CONNECTOR_ID,
    CONNECTOR_PERMISSION_GROUP_ID,
    CONNECTOR_PERMISSION_TABLE,
)
from umbod.core.persistence import AllOf, DatabaseSession, Equals, OneOf
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_TABLE

from ....models import ConnectorDefinition
from ....personal.tools import PersonalRuntimeAuthorizationQuery, PersonalRuntimeBinding, PersonalRuntimeUnavailable
from .binding_policy import PersonalAuthorizationBindingPolicy
from ...ports import CONNECTOR_DEFINITION_ADAPTER
from ...queries import query_all
from ...schema import CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE


async def bind_admitted_personal_connector(
    session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, policy: PersonalAuthorizationBindingPolicy,
) -> PersonalRuntimeBinding:
    try:
        definition = await _admit_connector(session, query, policy)
    except PersonalRuntimeUnavailable:
        raise
    except Exception:
        raise PersonalRuntimeUnavailable("Personal authorization requires reconnect") from None
    binding = await policy.bind(session, query, definition)
    if binding.key != query.key or binding.endpoint_url != definition.endpoint_url:
        raise PersonalRuntimeUnavailable("Personal authorization unavailable")
    return binding


async def _admit_connector(
    session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, policy: PersonalAuthorizationBindingPolicy,
) -> ConnectorDefinition:
    connector_id = query.key.connector_id
    row = await session.find_one(CONNECTOR_DEFINITION_TABLE, query_all(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, connector_id)))
    if row is None:
        raise PersonalRuntimeUnavailable("Personal connector unavailable")
    definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(row.document)
    if definition.connector_id != connector_id or not definition.is_personal or not policy.supports(definition):
        raise PersonalRuntimeUnavailable("Personal connector unavailable")
    if not await _has_connector_permission(session, query):
        raise PersonalRuntimeUnavailable("Personal connector unavailable")
    return definition


async def _has_connector_permission(session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery) -> bool:
    connector_id = query.key.connector_id
    publication = await session.find_one(PUBLICATION_STATE_TABLE, query_all(Equals(PUBLICATION_STATE_CONNECTOR_ID, connector_id)))
    if publication is None or not publication.published or not query.group_ids:
        return False
    permission = await session.find_one(
        CONNECTOR_PERMISSION_TABLE,
        query_all(AllOf((Equals(CONNECTOR_PERMISSION_CONNECTOR_ID, connector_id), OneOf(CONNECTOR_PERMISSION_GROUP_ID, query.group_ids)))),
    )
    return permission is not None
