from enum import Enum, auto
from re import fullmatch
from uuid import UUID, uuid4

from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    Equals,
    InsertCommand,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
)

from ..drafts import DraftReadUnavailable, DraftReceipt, DraftRevisionNotFound
from .evidence import authored_description_row
from .models import ManagedConnectorReceipt, PortableConnectorSubmission
from ..drafts.queries import shared_draft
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
    MANAGED_HTTP_TARGET_TABLE,
    MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedConnectorRow,
    ManagedHttpTargetRow,
    ManagedSubmissionActorRow,
    ManagedToolCatalogRow,
    ManagedToolDescriptions,
)


class _SubmissionLookupConflict(Enum):
    DIFFERENT_REVISION = auto()


class _MalformedStoredSubmission(ValueError):
    pass


class DatabaseManagedConnectorStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def find_submission(self, revision: DraftReceipt) -> ManagedConnectorReceipt | ManagedSubmissionMissing:
        try:
            async with self._database.read_session() as session:
                result = await _find_submission(session, revision)
        except (PersistenceOperationError, PersistenceBusyError, PersistenceDecodingError, _MalformedStoredSubmission):
            raise ManagedSubmissionLookupUnavailable() from None
        if result is _SubmissionLookupConflict.DIFFERENT_REVISION:
            raise ManagedSubmissionConflict()
        return result

    async def submit(self, submission: PortableConnectorSubmission) -> ManagedConnectorReceipt:
        write_started = False
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                existing = await _find_submission(session, submission.revision)
                if isinstance(existing, ManagedConnectorReceipt):
                    return existing
                if existing is _SubmissionLookupConflict.DIFFERENT_REVISION:
                    raise ManagedSubmissionConflict()
                await shared_draft(session, submission.revision.draft_id)
                write_started = True
                receipt = await _insert_submission(session, submission)
                await _insert_submission_evidence(session, str(receipt.connector_id), submission)
                await _insert_http_targets(session, receipt, submission)
                return receipt
        except (ManagedSubmissionConflict, ManagedSubmissionWriteUnconfirmed):
            raise
        except (
            PersistenceOperationError, PersistenceBusyError, PersistenceDecodingError,
            _MalformedStoredSubmission, DraftReadUnavailable, DraftRevisionNotFound,
        ):
            if not write_started:
                raise ManagedSubmissionLookupUnavailable() from None
            raise ManagedSubmissionWriteUnconfirmed() from None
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


async def _insert_submission_evidence(
    session: DatabaseSession, connector_id: str, submission: PortableConnectorSubmission,
) -> None:
    snapshot = submission.snapshot
    catalog = ManagedToolCatalogRow.from_descriptions(
        connector_id, ManagedToolDescriptions(tools=list(snapshot.tools)),
    )
    if not await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(row=catalog)):
        raise ManagedSubmissionWriteUnconfirmed()
    description = authored_description_row(connector_id, snapshot.capability_description)
    if not await session.insert(MANAGED_CAPABILITY_DESCRIPTION_TABLE, InsertCommand(row=description)):
        raise ManagedSubmissionWriteUnconfirmed()


async def _insert_http_targets(
    session: DatabaseSession, receipt: ManagedConnectorReceipt, submission: PortableConnectorSubmission,
) -> None:
    for target in submission.snapshot.http_targets:
        row = ManagedHttpTargetRow(
            connector_id=str(receipt.connector_id), revision_id=str(receipt.revision_id),
            target_id=target.target_id, description=target.description,
        )
        if not await session.insert(MANAGED_HTTP_TARGET_TABLE, InsertCommand(row=row)):
            raise ManagedSubmissionWriteUnconfirmed()


async def _find_submission(
    session: ReadSession, revision: DraftReceipt,
) -> ManagedConnectorReceipt | ManagedSubmissionMissing | _SubmissionLookupConflict:
    row = await session.find_one(
        MANAGED_CONNECTOR_TABLE, Query(Equals(DRAFT_ID, str(revision.draft_id)), AllFields(), Unordered()),
    )
    if row is None:
        return ManagedSubmissionMissing.NOT_SUBMITTED
    if row.status != "inactive" or not fullmatch(r"[0-9a-f]{64}", row.source_sha256):
        raise _MalformedStoredSubmission()
    connector_id = _stored_uuid(row.connector_id)
    revision_id = _stored_uuid(row.revision_id)
    if revision_id != revision.revision_id:
        return _SubmissionLookupConflict.DIFFERENT_REVISION
    if row.source_sha256 != revision.source_sha256:
        raise _MalformedStoredSubmission()
    return ManagedConnectorReceipt(connector_id, revision_id, "inactive")


def _stored_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise _MalformedStoredSubmission() from error


def _new_row(submission: PortableConnectorSubmission, receipt: ManagedConnectorReceipt) -> ManagedConnectorRow:
    snapshot = submission.snapshot
    return ManagedConnectorRow(
        draft_id=str(submission.revision.draft_id), connector_id=str(receipt.connector_id),
        revision_id=str(receipt.revision_id), source_sha256=submission.revision.source_sha256,
        profile_id=submission.profile_id, status=receipt.status, declared_connector_id=snapshot.declared_connector_id,
        display_name=snapshot.display_name, description=snapshot.description,
        configuration_schema_json=snapshot.configuration_schema_json,
    )
