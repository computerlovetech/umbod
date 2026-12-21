from datetime import UTC, datetime
from functools import partial
from hashlib import sha256

from pydantic import ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import (
    AllOf, Database, DatabaseSession, Equals, Fields, NoFilter, Query, ReadSession, Unordered, UpsertCommand,
)
from umbod.core.persistence.data_migrations import run_data_migration_once

from ..models import DiscoveredTool, DomainModel
from ..personal.oauth.configuration import PersonalOAuthConfigurationUnavailable
from ..personal.tools import PersonalToolObservation, PersonalToolPolicyUnavailable, contract_fingerprint
from .personal_binding_policy import PersonalAuthorizationBindingPolicy, ProjectedPersonalBinding
from .personal_oauth_configurations import load_personal_oauth_connector
from .personal_runtime_authorizations import SavedOAuthPersonalBindingPolicy
from .personal_tools_schema import (
    PERSONAL_TOOL_CATALOGUE_CONNECTOR_ID,
    PERSONAL_TOOL_CATALOGUE_ENDPOINT,
    PERSONAL_TOOL_CATALOGUE_NAMESPACE,
    PERSONAL_TOOL_CATALOGUE_REVISION,
    PERSONAL_TOOL_CATALOGUE_TABLE,
    PERSONAL_TOOL_OBSERVATION_TABLE,
    PersonalToolCatalogueKey,
    PersonalToolCatalogueRecord,
    PersonalToolCatalogueScope,
)
from .queries import query_all


class _CatalogueEntry(DomainModel):
    key: PersonalToolCatalogueKey
    tool: DiscoveredTool


def _scope(connector_id: str, namespace: str, revision: str, endpoint_url: str) -> PersonalToolCatalogueScope:
    return PersonalToolCatalogueScope(
        connector_id=connector_id, namespace=namespace, configuration_revision=revision,
        endpoint_digest=sha256(endpoint_url.encode()).hexdigest(),
    )


async def current_catalogue_scope(
    session: ReadSession, cipher: TextCipher, bindings: PersonalAuthorizationBindingPolicy,
    connector_id: str, namespace: str,
) -> PersonalToolCatalogueScope:
    try:
        definition, configuration = await load_personal_oauth_connector(session, cipher, connector_id)
    except PersonalOAuthConfigurationUnavailable:
        raise PersonalToolPolicyUnavailable("Personal connector unavailable") from None
    if not bindings.supports(definition):
        raise PersonalToolPolicyUnavailable("Personal connector unavailable")
    return _scope(connector_id, namespace, configuration.policy.revision, definition.endpoint_url)


def _sanitized(tool: DiscoveredTool) -> DiscoveredTool:
    return tool.model_copy(update={
        "title": tool.identity.downstream_name, "description": "", "meta": {}, "icons": (),
    })


async def save_catalogue_entries(
    session: DatabaseSession, cipher: TextCipher, observation: PersonalToolObservation, endpoint_url: str,
    *, known_keys: set[PersonalToolCatalogueKey],
) -> None:
    key = observation.key
    scope = _scope(key.connector_id, key.principal.namespace, observation.configuration_revision, endpoint_url)
    for tool in observation.tools:
        entry_key = PersonalToolCatalogueKey(**scope.model_dump(), fingerprint=contract_fingerprint(tool))
        if entry_key in known_keys:
            continue
        entry = _CatalogueEntry(key=entry_key, tool=_sanitized(tool))
        row = PersonalToolCatalogueRecord(**entry_key.model_dump(), document=cipher.encrypt(entry.model_dump_json()))
        await session.upsert(PERSONAL_TOOL_CATALOGUE_TABLE, UpsertCommand(key=entry_key, row=row))
        known_keys.add(entry_key)


async def read_catalogue_entries(
    session: ReadSession, cipher: TextCipher, scope: PersonalToolCatalogueScope,
) -> dict[str, DiscoveredTool]:
    rows = await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, query_all(AllOf((
        Equals(PERSONAL_TOOL_CATALOGUE_CONNECTOR_ID, scope.connector_id),
        Equals(PERSONAL_TOOL_CATALOGUE_NAMESPACE, scope.namespace),
        Equals(PERSONAL_TOOL_CATALOGUE_REVISION, scope.configuration_revision),
        Equals(PERSONAL_TOOL_CATALOGUE_ENDPOINT, scope.endpoint_digest),
    ))))
    available: dict[str, DiscoveredTool] = {}
    for row in rows:
        try:
            entry = _CatalogueEntry.model_validate_json(cipher.decrypt(row.document))
            tool = entry.tool
            if entry.key != PersonalToolCatalogueKey(**scope.model_dump(), fingerprint=row.fingerprint):
                continue
            if tool.identity.connector_id != scope.connector_id or contract_fingerprint(tool) != row.fingerprint:
                continue
        except (ConnectorConfigurationDecryptionError, ValueError):
            continue
        available[row.fingerprint] = _sanitized(tool)
    return available


async def import_personal_tool_catalogue(database: Database, cipher: TextCipher) -> None:
    await run_data_migration_once(database, "personal_tool_catalogue_v1", partial(_import_observations, cipher))


async def _import_observations(cipher: TextCipher, session: DatabaseSession) -> None:
    bindings = SavedOAuthPersonalBindingPolicy(cipher)
    now = datetime.now(UTC)
    rows = await session.find_many(PERSONAL_TOOL_OBSERVATION_TABLE, query_all(NoFilter()))
    projection = Fields(PersonalToolCatalogueKey, PERSONAL_TOOL_CATALOGUE_TABLE.key_codec.fields)
    known_keys = set(await session.find_many(PERSONAL_TOOL_CATALOGUE_TABLE, Query(NoFilter(), projection, Unordered())))
    for row in rows:
        try:
            observation = PersonalToolObservation.model_validate_json(cipher.decrypt(row.document))
            key = observation.key
            if (key.connector_id, key.principal.namespace, key.principal.subject) != (row.connector_id, row.namespace, row.subject):
                continue
            scope = await current_catalogue_scope(session, cipher, bindings, row.connector_id, row.namespace)
        except (ConnectorConfigurationDecryptionError, ValidationError, PersonalToolPolicyUnavailable):
            continue
        state = await bindings.read_projected_binding(session, key, now)
        if not isinstance(state, ProjectedPersonalBinding) or state.key != key:
            continue
        if state.configuration_revision != observation.configuration_revision:
            continue
        if _scope(row.connector_id, row.namespace, state.configuration_revision, state.endpoint_url) == scope:
            await save_catalogue_entries(session, cipher, observation, state.endpoint_url, known_keys=known_keys)
