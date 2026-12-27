from dataclasses import asdict, dataclass, field
from hashlib import sha256
from json import dumps
from uuid import UUID

from pydantic import ValidationError

from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import (
    AllFields, Equals, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, Query, ReadSession, Unordered,
)
from umbod.core.publishing.stores.schema import (
    PUBLICATION_STATE_CONNECTOR_ID, PUBLICATION_STATE_PROJECTION, PUBLICATION_STATE_TABLE,
)

from ..drafts.schema import DRAFT_ID, DRAFT_TABLE
from ..installed.models import InstalledOrigin, InstalledOriginUnavailable, SourceOrigin
from ..installed.queries import connector_origin
from .binding_registry import BINDING_STORES
from .catalog import check_configuration
from .catalog_models import (
    ManagedConfigurationField, ManagedConnectorConfiguration, ManagedConnectorSummary, SavedConfiguration, UnsavedConfiguration, managed_status,
)
from .configuration_schema import UnsupportedManagedConfiguration, pinned_configuration_fields
from .http_inventory import HTTP_INVENTORY
from .pinned_source import (
    PinnedSdkSourceUnavailable, PinnedRead, PinnedTargets, find_managed_connector, find_pinned_manifest, require_pinned_read,
)
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .readiness_store import configuration_generation
from .schema import (
    CONFIGURATION_CONNECTOR_ID, CONFIGURATION_REJECTION_CONNECTOR_ID, MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONFIGURATION_TABLE, MANAGED_READINESS_TABLE, READINESS_CONNECTOR_ID, ManagedConnectorRow,
)


@dataclass(frozen=True, slots=True)
class ConfigurationEvidence:
    current: ManagedConnectorConfiguration = field(repr=False)
    scope: PinnedTargets = field(repr=False)
    published: bool
    connection_test: bool


async def selected_origin(session: ReadSession, connector_id: UUID) -> SourceOrigin:
    try:
        origin = await connector_origin(session, connector_id)
    except InstalledOriginUnavailable:
        raise ManagedCatalogUnavailable() from None
    if isinstance(origin, InstalledOrigin) and not origin.selected:
        raise ManagedConnectorNotFound()
    return origin


def _digest(value: object) -> str:
    try:
        canonical = dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except (ValueError, RecursionError, TypeError):
        raise ManagedCatalogUnavailable() from None
    return sha256(canonical.encode()).hexdigest()


def _require_generation(value: str) -> None:
    try:
        if str(UUID(value)) != value:
            raise ManagedCatalogUnavailable()
    except ValueError:
        raise ManagedCatalogUnavailable() from None


async def _owner(session: ReadSession, origin: SourceOrigin, scope: PinnedTargets) -> tuple[object, ...]:
    receipt = scope.pin.revision
    if isinstance(origin, InstalledOrigin):
        if origin.draft_id != receipt.draft_id:
            raise ManagedCatalogUnavailable()
        return "installed", origin.key.name, origin.key.directory, origin.generation, origin.selected
    draft = await session.find_one(DRAFT_TABLE, Query(Equals(DRAFT_ID, str(receipt.draft_id)), AllFields(), Unordered()))
    if draft is None:
        raise ManagedCatalogUnavailable()
    return "mcp", draft.issuer, draft.subject


async def _saved(
    session: ReadSession, identifier: str, fields: tuple[ManagedConfigurationField, ...],
) -> SavedConfiguration | UnsavedConfiguration:
    row = await session.find_one(MANAGED_CONFIGURATION_TABLE, Query(
        Equals(CONFIGURATION_CONNECTOR_ID, identifier), AllFields(), Unordered(),
    ))
    if row is None:
        return UnsavedConfiguration.NOT_SAVED
    saved = check_configuration(fields, row.configuration.root)
    if not isinstance(saved, SavedConfiguration):
        raise ManagedCatalogUnavailable()
    return saved


async def _readiness(session: ReadSession, identifier: str) -> tuple[str, ...]:
    state = await session.find_one(MANAGED_READINESS_TABLE, Query(
        Equals(READINESS_CONNECTOR_ID, identifier), AllFields(), Unordered(),
    ))
    if state is None:
        return ()
    _require_generation(state.generation)
    if state.ready:
        return state.generation, "ready"
    rejection = await session.find_one(MANAGED_CONFIGURATION_REJECTION_TABLE, Query(
        Equals(CONFIGURATION_REJECTION_CONNECTOR_ID, identifier), AllFields(), Unordered(),
    ))
    rejected = rejection is not None and rejection.generation == state.generation
    return state.generation, "rejected" if rejected else "unchecked"


async def _binding_evidence(session: ReadSession, connector_id: UUID, scope: PinnedTargets) -> dict[str, object]:
    revision_id = scope.pin.revision.revision_id
    result: dict[str, object] = {}
    for store in BINDING_STORES:
        group = scope.targets.for_kind(store.declarations.key)
        declared = {item.target_id: item.description for item in group.declarations}
        generations = await store.revision_generations(session, connector_id, revision_id)
        rows = await store.credentials.for_revision(session, connector_id, revision_id)
        bindings: dict[str, str] = {}
        for row in rows:
            if generations.get(row.target_id) != row.version:
                raise ManagedCatalogUnavailable()
            bindings[row.target_id] = _digest(row.model_dump(mode="json"))
        result[group.key.kind] = {
            name: (declared.get(name), generations.get(name, "initial"), bindings.get(name))
            for name in declared.keys() | generations.keys() | bindings.keys()
        }
    return result


async def find_configuration_evidence(session: ReadSession, connector_id: UUID) -> PinnedRead[ConfigurationEvidence]:
    try:
        managed = await find_managed_connector(session, connector_id)
        if not isinstance(managed, ManagedConnectorRow):
            return managed
        return await _capture(session, connector_id, managed)
    except (
        PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, PinnedSdkSourceUnavailable,
        UnsupportedManagedConfiguration, ValidationError,
    ):
        raise ManagedCatalogUnavailable() from None


async def read_configuration_evidence(session: ReadSession, connector_id: UUID) -> ConfigurationEvidence:
    return require_pinned_read(await find_configuration_evidence(session, connector_id))


async def _publication(session: ReadSession, connector_id: UUID) -> tuple[bool, bool, int]:
    publication = await session.find_one(PUBLICATION_STATE_TABLE, Query(
        Equals(PUBLICATION_STATE_CONNECTOR_ID, sdk_permission_id(connector_id)), PUBLICATION_STATE_PROJECTION, Unordered(),
    ))
    if publication is None:
        return False, False, 0
    if publication.revision < 1:
        raise ManagedCatalogUnavailable()
    return publication.published, publication.previously_published, publication.revision


async def _capture(session: ReadSession, connector_id: UUID, managed: ManagedConnectorRow) -> ConfigurationEvidence:
    origin = await selected_origin(session, connector_id)
    bundle, _ = require_pinned_read(await find_pinned_manifest(session, managed))
    scope = PinnedTargets(bundle.pin, bundle.targets)
    receipt = scope.pin.revision
    fields = pinned_configuration_fields(managed.configuration_schema_json)
    saved = await _saved(session, managed.connector_id, fields)
    generation = await configuration_generation(session, connector_id)
    if generation != "initial" or isinstance(saved, SavedConfiguration):
        _require_generation(generation)
    published, previously_published, publication_revision = await _publication(session, connector_id)
    readiness = await _readiness(session, managed.connector_id)
    revision = _digest({
        "connector": managed.model_dump(mode="json", exclude={"configuration_schema_json"}),
        "schema": [asdict(item) for item in fields],
        "owner": await _owner(session, origin, scope),
        "snapshot": bundle.snapshot_sha256,
        "settings": saved.values if isinstance(saved, SavedConfiguration) else None,
        "generation": generation,
        "readiness": readiness,
        "publication": (published, publication_revision),
        "targets": await _binding_evidence(session, connector_id, scope),
    })
    configured = isinstance(saved, SavedConfiguration)
    summary = ManagedConnectorSummary(
        connector_id, managed.display_name, managed.description,
        managed_status(configured=configured, published=published, previously_published=previously_published),
        configured, origin,
    )
    current = ManagedConnectorConfiguration(summary, fields, saved, str(receipt.revision_id), generation, revision)
    ready = isinstance(saved, SavedConfiguration) and "ready" in readiness
    target = bundle.inventory.capabilities.connection_test_target
    eligible = ready and bool(target) and any(
        item.target_id == target and not item.token_headers for item in scope.targets.for_kind(HTTP_INVENTORY).declarations
    )
    return ConfigurationEvidence(current, scope, published, eligible)
