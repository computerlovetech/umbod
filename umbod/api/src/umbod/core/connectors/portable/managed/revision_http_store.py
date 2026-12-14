from collections.abc import Mapping
from uuid import UUID

from umbod.core.persistence import AllFields, AllOf, DatabaseSession, DeleteQuery, Equals, InsertCommand, Query, ReadSession, Unordered

from .http_authentication import (
    PortableHttpAuthentication, PortableHttpAuthenticationSnapshot, PortableHttpAuthorizationUnavailable,
    accepts_credentials,
)
from .http_authentication_store import DatabasePortableHttpAuthenticationStore, authentication_rows
from .models import ManagedHttpTargetDeclaration
from .revision_dependencies import required_replacements
from .schema import (
    GENERATION_CONNECTOR, GENERATION_REVISION, HTTP_AUTHENTICATION_CONNECTOR_ID, HTTP_BINDING_GENERATIONS, HTTP_TARGET_CONNECTOR_ID,
    MANAGED_HTTP_AUTHENTICATION_TABLE, MANAGED_HTTP_TARGET_TABLE, ManagedHttpTargetKey, ManagedHttpTargetRow,
)


async def binding_generations(
    session: ReadSession, connector_id: UUID, revision_id: UUID,
) -> dict[str, str]:
    rows = await session.find_many(HTTP_BINDING_GENERATIONS, Query(AllOf((
        Equals(GENERATION_CONNECTOR, str(connector_id)), Equals(GENERATION_REVISION, str(revision_id)),
    )), AllFields(), Unordered()))
    return {row.target_id: row.generation for row in rows}


async def insert_http_targets(
    session: DatabaseSession, connector_id: UUID, revision_id: UUID, targets: tuple[ManagedHttpTargetDeclaration, ...],
) -> None:
    for target in targets:
        row = ManagedHttpTargetRow(
            connector_id=str(connector_id), revision_id=str(revision_id),
            target_id=target.target_id, description=target.description,
        )
        if not await session.insert(MANAGED_HTTP_TARGET_TABLE, InsertCommand(row=row)):
            raise PortableHttpAuthorizationUnavailable()


async def install_revision_http(
    session: DatabaseSession, store: DatabasePortableHttpAuthenticationStore, connector_id: UUID,
    previous: PortableHttpAuthenticationSnapshot, candidate_revision_id: UUID,
    targets: tuple[ManagedHttpTargetDeclaration, ...], replacements: Mapping[str, PortableHttpAuthentication],
) -> None:
    if replacements.keys() != required_replacements(previous, targets):
        raise PortableHttpAuthorizationUnavailable()
    for target in targets:
        if target.target_id in replacements and not accepts_credentials(target, replacements[target.target_id]):
            raise PortableHttpAuthorizationUnavailable()

    retained = {}
    if len(replacements) < len(targets):
        rows = await authentication_rows(session, connector_id, previous.active_revision_id)
        retained = {row.target_id: row for row in rows}
    await _clear_http_bindings(session, str(connector_id))
    await insert_http_targets(session, connector_id, candidate_revision_id, targets)

    for target in targets:
        key = ManagedHttpTargetKey(
            connector_id=str(connector_id), revision_id=str(candidate_revision_id), target_id=target.target_id,
        )
        if target.target_id in replacements:
            await store.install_binding(session, key, replacements[target.target_id], target)
        elif target.target_id in retained and target.target_id in previous.configured:
            await store.retain_in_session(
                session, key, retained[target.target_id], previous.configured[target.target_id], target,
            )
        else:
            raise PortableHttpAuthorizationUnavailable()


async def _clear_http_bindings(session: DatabaseSession, identifier: str) -> None:
    await session.delete(MANAGED_HTTP_AUTHENTICATION_TABLE, DeleteQuery(Equals(HTTP_AUTHENTICATION_CONNECTOR_ID, identifier)))
    await session.delete(HTTP_BINDING_GENERATIONS, DeleteQuery(Equals(GENERATION_CONNECTOR, identifier)))
    await session.delete(MANAGED_HTTP_TARGET_TABLE, DeleteQuery(Equals(HTTP_TARGET_CONNECTOR_ID, identifier)))
