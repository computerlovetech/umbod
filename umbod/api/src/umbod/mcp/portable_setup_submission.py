from typing import Annotated, Literal, NotRequired
from uuid import UUID

from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import Field, TypeAdapter

from umbod.core.administrator.models import PortableConnectorId
from umbod.core.connectors.portable.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.portable.setup import SetupFailure
from umbod.core.connectors.portable.setup.inspection import inspect_portable_setup
from umbod.core.identity.portable import portable_permission_id
from umbod.core.persistence import Database

from .portable_draft_contracts import SubmissionPresentation
from .portable_targets import TARGET_LABELS, TARGETS, TargetSubmission, inspect_targets


class SubmissionOutput(TargetSubmission):
    connector_id: PortableConnectorId
    revision_id: Annotated[UUID, Field(description="Submitted revision from the historical receipt. This is not a read of the active pin.")]
    status: Literal["inactive"]
    active_revision_id: NotRequired[Annotated[UUID, Field(description=f"Current active revision at the time of this response. Omitted when there are no {TARGET_LABELS} targets or current state cannot be read.")]]


_OUTPUT = TypeAdapter(SubmissionOutput)


def submission_presentation(database: Database) -> SubmissionPresentation:
    async def render(receipt: ManagedConnectorReceipt) -> ToolResult:
        projection = SubmissionOutput(
            connector_id=portable_permission_id(receipt.connector_id), revision_id=receipt.revision_id, status=receipt.status,
        )
        snapshot = await inspect_portable_setup(database, receipt.connector_id)
        if isinstance(snapshot, SetupFailure):
            guidance = "The submission receipt is confirmed, but current setup candidates could not be read. Use admin_inspect with read_connector_configuration before preparing setup."
        elif not snapshot.targets.references:
            guidance = "Use admin_inspect with read_connector_configuration for the current active_revision_id and settings before preparing a settings-only review."
        else:
            inspection = inspect_targets(snapshot)
            projection["active_revision_id"] = snapshot.active_revision_id
            instructions = " ".join(entry.submission(inspection, projection) for entry in TARGETS.entries)
            guidance = (
                f"Managed connector_id: {projection['connector_id']}. Current active_revision_id: {snapshot.active_revision_id}. "
                f"{instructions} The submission revision_id is historical."
            )

        return ToolResult(
            content=[TextContent(type="text", text=guidance)],
            structured_content=_OUTPUT.dump_python(projection, mode="json"),
        )

    return SubmissionPresentation(
        render=render, output_schema=_OUTPUT.json_schema(),
        description_suffix=(
            " Use admin_inspect with read_connector_configuration for current fields and revision. "
            f"For connectors with {TARGET_LABELS} targets the response also reads the current active_revision_id, "
            + " and ".join(name for entry in TARGETS.entries for name in entry.submission_fields)
            + " for admin_apply operation update_connector_configuration with proposal.operation configure, when available. "
            "Do not substitute the historical revision_id or the draft head."
        ),
    )
