from base64 import b64encode
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import batched
from uuid import UUID

from umbod_sdk.connector_sources.assets import ICON_FILENAME

from umbod.core.persistence import AllFields, AnyOf, OneOf, Query, ReadSession, Unordered

from ..drafts.queries import revision_filter
from ..drafts.schema import REVISION_TABLE, REVISION_VALIDATION_TABLE, VALIDATION_REVISION_ID, RevisionRow
from ..installed.models import McpOrigin
from ..installed.schema import SYSTEM_ISSUER, SYSTEM_SUBJECT
from ..source import InvalidConnectorSource, SourceBundle, decode_source
from .pinned_source import EffectiveSdkPin, effective_pin
from .catalog_reads import SelectedCatalog, read_selected
from .schema import ACTIVE_REVISION_CONNECTOR_ID, MANAGED_ACTIVE_REVISION_TABLE, ManagedConnectorRow


@dataclass(frozen=True, slots=True)
class VerifiedSource:
    pin: EffectiveSdkPin
    icon_data_url: str = field(repr=False)


async def _approved_pins(
    session: ReadSession, catalog: SelectedCatalog, managed: tuple[ManagedConnectorRow, ...],
) -> dict[UUID, EffectiveSdkPin]:
    ids = tuple(row.connector_id for row in managed)
    active = await session.find_many(
        MANAGED_ACTIVE_REVISION_TABLE, Query(OneOf(ACTIVE_REVISION_CONNECTOR_ID, ids), AllFields(), Unordered()),
    )
    overrides = {row.connector_id: row for row in active}
    shared: dict[UUID, EffectiveSdkPin] = {}
    installed: dict[UUID, EffectiveSdkPin] = {}
    for row in managed:
        selected = overrides.get(row.connector_id, row)
        try:
            pin = effective_pin(row.draft_id, selected)
        except ValueError:
            continue
        if not pin.profile_id.strip() or str(pin.revision.revision_id) != selected.revision_id or str(pin.revision.draft_id) != row.draft_id:
            continue
        if catalog.origins[row.connector_id] is McpOrigin.MCP:
            shared[UUID(row.connector_id)] = pin
        elif row.connector_id in overrides:
            installed[UUID(row.connector_id)] = pin
    if not installed:
        return shared
    revisions = tuple(str(pin.revision.revision_id) for pin in installed.values())
    validations = await session.find_many(
        REVISION_VALIDATION_TABLE, Query(OneOf(VALIDATION_REVISION_ID, revisions), AllFields(), Unordered()),
    )
    deliveries = {
        (row.draft_id, row.revision_id, row.profile_id) for row in validations
        if (row.status, row.issuer, row.subject) == ("valid", SYSTEM_ISSUER, SYSTEM_SUBJECT)
    }
    return shared | {
        key: pin for key, pin in installed.items()
        if (str(pin.revision.draft_id), str(pin.revision.revision_id), pin.profile_id) in deliveries
    }


def _verified_sources(revisions: Sequence[RevisionRow], pins: dict[UUID, EffectiveSdkPin]) -> dict[UUID, VerifiedSource]:
    owners = {
        (str(pin.revision.draft_id), str(pin.revision.revision_id), pin.revision.source_sha256): key
        for key, pin in pins.items()
    }
    verified: dict[UUID, VerifiedSource] = {}
    for row in revisions:
        identity = row.draft_id, row.revision_id, row.source_sha256
        if identity not in owners:
            continue
        try:
            source = decode_source(row.source, row.source_sha256)
        except InvalidConnectorSource:
            continue
        icon = ""
        if isinstance(source, SourceBundle):
            for name, content in source.files:
                if name == ICON_FILENAME:
                    icon = "data:image/svg+xml;base64," + b64encode(content.encode("utf-8")).decode("ascii")
        owner = owners[identity]
        verified[owner] = VerifiedSource(pins[owner], icon)
    return verified


async def read_verified_sources(session: ReadSession, catalog: SelectedCatalog) -> dict[UUID, VerifiedSource]:
    sources: dict[UUID, VerifiedSource] = {}
    for batch in batched(catalog.rows, 100):
        pins = await _approved_pins(session, catalog, batch)
        if not pins:
            continue
        predicate = AnyOf(tuple(
            revision_filter(str(pin.revision.draft_id), str(pin.revision.revision_id)) for pin in pins.values()
        ))
        revisions = await session.find_many(REVISION_TABLE, Query(predicate, AllFields(), Unordered()))
        sources.update(_verified_sources(revisions, pins))
    return sources


async def read_managed_icons(session: ReadSession, connector_ids: tuple[UUID, ...] | SelectedCatalog) -> dict[UUID, str]:
    if isinstance(connector_ids, SelectedCatalog):
        sources = await read_verified_sources(session, connector_ids)
    else:
        sources = {}
        for ids in batched(dict.fromkeys(connector_ids), 100):
            sources.update(await read_verified_sources(session, await read_selected(session, ids)))
    return {key: item.icon_data_url for key, item in sources.items() if item.icon_data_url}
