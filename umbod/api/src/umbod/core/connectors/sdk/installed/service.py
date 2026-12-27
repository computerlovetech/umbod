from collections import Counter
from collections.abc import Mapping
from hashlib import sha256
from json import dumps
from logging import getLogger
from uuid import UUID, uuid4

from umbod.core.persistence import Database, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError

from ..draft_validation import DraftValidationUnavailable, SdkDraftValidation
from ..draft_validation.models import ValidatedManifestSnapshot, ValidatedSource
from ..draft_validation.ports import DraftSourceValidator
from ..drafts import DatabaseDraftStore, DraftReceipt, DraftRevision, SdkConnectorDrafts
from ..managed.configuration_schema import UnsupportedManagedConfiguration, UnsupportedManagedManifest, inactive_connector_snapshot
from ..source import ConnectorSource, InvalidConnectorSource, as_bundle, source_digest
from .models import (
    DeliveryFailure, InstalledBatch, InstalledDelivery, InstalledKey, InstalledOriginUnavailable, InstalledSelection, ReconcileResult,
)
from .ports import InstalledReader
from .store import AssociationChanged, DatabaseInstalledStore


def _fingerprint(value: object) -> str:
    return sha256(dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _read_sources(selection: InstalledSelection, reader: InstalledReader) -> dict[InstalledKey, ConnectorSource | DeliveryFailure]:
    sources: dict[InstalledKey, ConnectorSource | DeliveryFailure] = {}
    for package in selection.packages:
        try:
            contents = reader.read(package)
        except (InvalidConnectorSource, OSError):
            contents = {}
        for directory in package.directories:
            key = InstalledKey(package.name, directory)
            sources[key] = contents.get(directory, DeliveryFailure(key, "unavailable"))
    return sources


async def _validate(
    key: InstalledKey, source: ConnectorSource, draft_id: UUID, validation: SdkDraftValidation,
) -> InstalledDelivery | DeliveryFailure:
    try:
        receipt = DraftReceipt(draft_id, uuid4(), source_digest(as_bundle(source)).hex())
        revision = DraftRevision(receipt, source)
        report = await validation.validate_delivery(revision)
    except InvalidConnectorSource:
        return DeliveryFailure(key, "invalid")
    except DraftValidationUnavailable:
        return DeliveryFailure(key, "inconclusive")
    outcome = report.outcome
    if outcome.status == "invalid" or not isinstance(outcome, ValidatedSource):
        return DeliveryFailure(key, "invalid")
    return InstalledDelivery(key, revision, report.profile_id, outcome.manifest)


def delivery_failures(manifests: Mapping[InstalledKey, ValidatedManifestSnapshot]) -> dict[InstalledKey, DeliveryFailure]:
    identities = {key: (key.name, manifest.connector_id.casefold()) for key, manifest in manifests.items()}
    counts = Counter(identities.values())
    failures: dict[InstalledKey, DeliveryFailure] = {}
    for key, manifest in manifests.items():
        if counts[identities[key]] > 1:
            failures[key] = DeliveryFailure(key, "duplicate")
            continue
        try:
            inactive_connector_snapshot(manifest)
        except (UnsupportedManagedConfiguration, UnsupportedManagedManifest):
            failures[key] = DeliveryFailure(key, "unsupported")
    return failures


async def _prepare(
    selection: InstalledSelection, sources: dict[InstalledKey, ConnectorSource | DeliveryFailure],
    draft_ids: dict[InstalledKey, UUID], validation: SdkDraftValidation,
) -> InstalledBatch:
    outcomes: list[InstalledDelivery | DeliveryFailure] = []
    for key, source in sorted(sources.items()):
        if isinstance(source, DeliveryFailure):
            outcomes.append(source)
        else:
            outcomes.append(await _validate(key, source, draft_ids[key] if key in draft_ids else uuid4(), validation))
    failures = delivery_failures({item.key: item.snapshot for item in outcomes if isinstance(item, InstalledDelivery)})
    distinct = tuple(failures.get(item.key, item) for item in outcomes)
    selected = _fingerprint(sorted((p.name, p.dist_info, sorted(p.directories)) for p in selection.packages))
    snapshot = _fingerprint((selected, [
        (item.key.name, item.key.directory, item.code if isinstance(item, DeliveryFailure) else (
            item.revision.receipt.source_sha256, item.profile_id, _fingerprint(item.snapshot.model_dump(mode="json")),
        ))
        for item in distinct
    ]))
    return InstalledBatch(selection.generation, selected, snapshot, distinct)


async def reconcile_installed(
    database: Database, selection: InstalledSelection, validator: DraftSourceValidator, reader: InstalledReader,
) -> ReconcileResult:
    store = DatabaseInstalledStore(database)
    validation = SdkDraftValidation(SdkConnectorDrafts(DatabaseDraftStore(database)), validator, 1)
    sources = _read_sources(selection, reader)
    for _ in range(len(sources) + 1):
        try:
            draft_ids = await store.draft_ids()
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError, ValueError, InstalledOriginUnavailable):
            return ReconcileResult.UNAVAILABLE
        batch = await _prepare(selection, sources, draft_ids, validation)
        try:
            result = await store.reconcile(batch)
        except AssociationChanged:
            continue
        if result in (ReconcileResult.APPLIED, ReconcileResult.UNCHANGED):
            for outcome in batch.outcomes:
                if isinstance(outcome, DeliveryFailure):
                    getLogger(__name__).warning(
                        "Installed connector delivery failed: %s/%s (%s)", outcome.key.name, outcome.key.directory, outcome.code,
                    )
        return result
    return ReconcileResult.UNAVAILABLE
