from typing import Annotated, Literal, NotRequired, TypedDict
from uuid import UUID

from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import Field, TypeAdapter

from umbod.core.administrator.models import PortableConnectorId
from umbod.core.connectors.portable.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.portable.setup import SetupFailure
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.setup.inspection import inspect_portable_setup
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import Database

from .portable_draft_contracts import SubmissionPresentation
from .connector_setup_contracts import TARGET_ID_PATTERN


class SubmissionOutput(TypedDict):
    connector_id: PortableConnectorId
    revision_id: Annotated[UUID, Field(description="Submitted revision from the historical receipt. This is not a read of the active pin.")]
    status: Literal["inactive"]
    active_revision_id: NotRequired[Annotated[UUID, Field(description="Current active revision at the time of this response. Omitted when there are no HTTP targets or current state cannot be read.")]]
    http_targets: NotRequired[tuple[ManagedHttpTargetDeclaration, ...]]
    eligible_target_ids: NotRequired[Annotated[list[Annotated[str, Field(pattern=TARGET_ID_PATTERN)]], Field(description="Declared, unconfigured targets on an unpublished connector. Omitted when there are no HTTP targets or current state cannot be read.")]]


_OUTPUT = TypeAdapter(SubmissionOutput)


def submission_presentation(database: Database) -> SubmissionPresentation:
    async def render(receipt: ManagedConnectorReceipt) -> ToolResult:
        projection = SubmissionOutput(
            connector_id=portable_permission_id(receipt.connector_id), revision_id=receipt.revision_id, status=receipt.status,
        )
        snapshot = await inspect_portable_setup(database, receipt.connector_id)
        if isinstance(snapshot, SetupFailure):
            guidance = "The submission receipt is confirmed, but current setup candidates could not be read. Use admin_inspect with inspect_existing before preparing setup."
        elif not (http := snapshot.for_kind(HTTP_INVENTORY)).target_ids:
            guidance = "Use admin_inspect with inspect_existing for the current active_revision_id and settings before preparing a settings-only review."
        else:
            projection["active_revision_id"] = snapshot.active_revision_id
            projection["http_targets"] = http.declarations
            projection["eligible_target_ids"] = list(http.eligible_target_ids)
            targets = ", ".join(projection["eligible_target_ids"]) or "none"
            guidance = (
                f"Managed connector_id: {projection['connector_id']}. Current active_revision_id: {snapshot.active_revision_id}. "
                f"Eligible target IDs: {targets}. Use these current IDs to prepare HTTP setup. The submission revision_id is historical."
            )

        return ToolResult(
            content=[TextContent(type="text", text=guidance)],
            structured_content=_OUTPUT.dump_python(projection, mode="json"),
        )

    return SubmissionPresentation(
        render=render, output_schema=_OUTPUT.json_schema(),
        description_suffix=" Use admin_inspect with inspect_existing for current fields and revision. For connectors with HTTP targets the response also reads the current active_revision_id, http_targets and eligible_target_ids for admin_apply operation prepare_connector_setup with proposal.operation configure, when available. Do not substitute the historical revision_id or the draft head.",
    )
