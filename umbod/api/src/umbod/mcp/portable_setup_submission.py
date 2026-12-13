from typing import Annotated, Literal, NotRequired, TypedDict
from uuid import UUID

from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import Field, TypeAdapter

from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.setup import is_published
from umbod.core.persistence import Database, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError

from .portable_draft_contracts import SubmissionPresentation
from .connector_setup_contracts import TARGET_ID_PATTERN


class SubmissionOutput(TypedDict):
    connector_id: UUID
    revision_id: Annotated[UUID, Field(description="Submitted revision from the historical receipt. This is not a read of the active pin.")]
    status: Literal["inactive"]
    active_revision_id: NotRequired[Annotated[UUID, Field(description="Current active revision at the time of this response. Omitted when there are no HTTP targets or current state cannot be read.")]]
    eligible_target_ids: NotRequired[Annotated[list[Annotated[str, Field(pattern=TARGET_ID_PATTERN)]], Field(description="Declared, unconfigured targets on an unpublished connector. Omitted when there are no HTTP targets or current state cannot be read.")]]


_OUTPUT = TypeAdapter(SubmissionOutput)


def submission_presentation(
    database: Database, bindings: DatabasePortableHttpAuthenticationStore,
) -> SubmissionPresentation:
    async def render(receipt: ManagedConnectorReceipt) -> ToolResult:
        projection = SubmissionOutput(
            connector_id=receipt.connector_id, revision_id=receipt.revision_id, status=receipt.status,
        )
        try:
            async with database.read_session() as session:
                snapshot = await bindings.read_in_session(session, receipt.connector_id)
                if not snapshot.targets:
                    return ToolResult(structured_content=_OUTPUT.dump_python(projection, mode="json"))
                published = await is_published(session, receipt.connector_id)
        except (
            ManagedCatalogUnavailable, ManagedConnectorNotFound, PinnedPortableSourceUnavailable,
            PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
        ):
            guidance = "The submission receipt is confirmed, but current setup candidates could not be read. Do not prepare from the historical revision_id; inspect the connector in Administration."
        else:
            projection["active_revision_id"] = snapshot.active_revision_id
            projection["eligible_target_ids"] = sorted(
                target.target_id for target in snapshot.targets if target.target_id not in snapshot.configured
            ) if not published else []
            targets = ", ".join(projection["eligible_target_ids"]) or "none"
            guidance = (
                f"Managed connector_id: {receipt.connector_id}. Current active_revision_id: {snapshot.active_revision_id}. "
                f"Eligible target IDs: {targets}. Use these current IDs to prepare HTTP setup. The submission revision_id is historical."
            )

        return ToolResult(
            content=[TextContent(type="text", text=guidance)],
            structured_content=_OUTPUT.dump_python(projection, mode="json"),
        )

    return SubmissionPresentation(
        render=render, output_schema=_OUTPUT.json_schema(),
        description_suffix=" For connectors with HTTP targets the response also reads the current active_revision_id and eligible_target_ids for connector_prepare_setup operation prepare_portable_http, when available. Do not substitute the historical revision_id or the draft head.",
    )
