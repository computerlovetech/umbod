from uuid import UUID, uuid4

from umbod.core.persistence import AllFields, Database, DatabaseSession, Equals, InsertCommand, Query, ReadSession, TransactionMode, Unordered, UpsertCommand

from ..drafts import DraftReceipt
from .models import ManagedConnectorReceipt, PortableConnectorSubmission
from .pinned_source import read_active_revision
from .ports import (
    ManagedSubmissionConflict,
    ManagedSubmissionLookupUnavailable,
    ManagedSubmissionMissing,
    ManagedSubmissionWriteUnconfirmed,
)
from .schema import (
    DRAFT_ID,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedCapabilityDescriptionKey,
    ManagedCapabilityDescriptionRow,
    ManagedConnectorRow,
    ManagedStoredTools,
    ManagedSubmissionActorRow,
    ManagedToolCatalogKey,
    ManagedToolCatalogRow,
    ManagedToolDescriptions,
)


class DatabaseManagedConnectorStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def find_submission(self, revision: DraftReceipt) -> ManagedConnectorReceipt | ManagedSubmissionMissing:
        try:
            async with self._database.read_session() as session:
                receipt = await _find_submission(session, revision)
                if isinstance(receipt, ManagedConnectorReceipt):
                    if await read_active_revision(session, str(receipt.connector_id)) is not None:
                        return receipt
                    catalog = await _read_tool_catalog(session, receipt.connector_id)
                    if catalog is None or not isinstance(catalog.tool_keys.root, ManagedToolDescriptions):
                        return ManagedSubmissionMissing.TOOL_CATALOG_NOT_SAVED
                return receipt
        except ManagedSubmissionConflict:
            raise
        except Exception:
            raise ManagedSubmissionLookupUnavailable() from None

    async def submit(self, submission: PortableConnectorSubmission) -> ManagedConnectorReceipt:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                receipt = await _find_submission(session, submission.revision)
                previous = None
                if isinstance(receipt, ManagedConnectorReceipt):
                    if await read_active_revision(session, str(receipt.connector_id)) is not None:
                        return receipt
                    previous = await _read_tool_catalog(session, receipt.connector_id)
                    if previous is not None and isinstance(previous.tool_keys.root, ManagedToolDescriptions):
                        return receipt
                else:
                    receipt = await _insert_submission(session, submission)
                catalog = ManagedToolCatalogRow(
                    connector_id=str(receipt.connector_id),
                    tool_keys=ManagedStoredTools(ManagedToolDescriptions(tools=list(submission.snapshot.tools))),
                )
                if previous is not None:
                    if previous.tool_keys.keys() != catalog.tool_keys.keys():
                        raise ManagedSubmissionConflict()
                    await session.upsert(
                        MANAGED_TOOL_CATALOG_TABLE,
                        UpsertCommand(key=ManagedToolCatalogKey(connector_id=catalog.connector_id), row=catalog),
                    )
                elif not await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(row=catalog)):
                    raise ManagedSubmissionWriteUnconfirmed()
                await _save_capability_description(session, catalog.connector_id, submission)
                return receipt
        except (ManagedSubmissionConflict, ManagedSubmissionWriteUnconfirmed):
            raise
        except Exception:
            raise ManagedSubmissionWriteUnconfirmed() from None


async def _insert_submission(
    session: DatabaseSession, submission: PortableConnectorSubmission,
) -> ManagedConnectorReceipt:
    receipt = ManagedConnectorReceipt(uuid4(), submission.revision.revision_id, "inactive")
    row = _new_row(submission, receipt)
    if not await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=row)):
        raise ManagedSubmissionWriteUnconfirmed()
    submitter = submission.submitted_by
    actor = ManagedSubmissionActorRow(draft_id=row.draft_id, issuer=submitter.issuer, subject=submitter.subject)
    if not await session.insert(MANAGED_SUBMISSION_ACTOR_TABLE, InsertCommand(row=actor)):
        raise ManagedSubmissionWriteUnconfirmed()
    return receipt


async def _save_capability_description(
    session: DatabaseSession, connector_id: str, submission: PortableConnectorSubmission,
) -> None:
    description = submission.snapshot.capability_description
    if isinstance(description, str):
        await session.upsert(
            MANAGED_CAPABILITY_DESCRIPTION_TABLE,
            UpsertCommand(
                key=ManagedCapabilityDescriptionKey(connector_id=connector_id),
                row=ManagedCapabilityDescriptionRow(connector_id=connector_id, description=description),
            ),
        )


async def _find_submission(
    session: ReadSession, revision: DraftReceipt,
) -> ManagedConnectorReceipt | ManagedSubmissionMissing:
    row = await session.find_one(
        MANAGED_CONNECTOR_TABLE, Query(Equals(DRAFT_ID, str(revision.draft_id)), AllFields(), Unordered()),
    )
    if row is None:
        return ManagedSubmissionMissing.NOT_SUBMITTED
    if row.revision_id != str(revision.revision_id):
        raise ManagedSubmissionConflict()
    if row.source_sha256 != revision.source_sha256 or row.status != "inactive":
        raise ValueError("Invalid managed submission record")
    return ManagedConnectorReceipt(UUID(row.connector_id), UUID(row.revision_id), "inactive")


async def _read_tool_catalog(session: ReadSession, connector_id: UUID) -> ManagedToolCatalogRow | None:
    return await session.find_one(
        MANAGED_TOOL_CATALOG_TABLE,
        Query(Equals(MANAGED_TOOL_CATALOG_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )


def _new_row(submission: PortableConnectorSubmission, receipt: ManagedConnectorReceipt) -> ManagedConnectorRow:
    snapshot = submission.snapshot
    return ManagedConnectorRow(
        draft_id=str(submission.revision.draft_id), connector_id=str(receipt.connector_id),
        revision_id=str(receipt.revision_id), source_sha256=submission.revision.source_sha256,
        profile_id=submission.profile_id, status=receipt.status, declared_connector_id=snapshot.declared_connector_id,
        display_name=snapshot.display_name, description=snapshot.description,
        configuration_schema_json=snapshot.configuration_schema_json,
    )
