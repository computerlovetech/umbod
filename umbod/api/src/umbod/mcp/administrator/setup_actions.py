from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Literal, NotRequired, TypedDict
from uuid import UUID

from fastmcp.apps.config import AppConfig, app_config_to_meta_dict
from fastmcp.exceptions import ToolError
from fastmcp.tools import Tool, ToolResult
from fastmcp.utilities.authorization import AuthContext
from pydantic import ConfigDict, PrivateAttr, TypeAdapter, ValidationError, with_config

from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration, PortableRuntimeConflict, PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.setup import PortableSetupService, NeedsAttention, Ready, SetupFailure, WaitingForUser
from umbod.core.connectors.portable.setup.models import ConfigurationInput
from umbod.mcp.portable_targets import TARGETS, TargetReviewFields
from umbod.mcp.portable_drafts import PortableDraftAccess
from umbod.mcp.tools.registration import McpObservedToolRegistrar, tool_result_is_error

from .setup_app import setup_app_available


type Administration = Callable[[], AbstractAsyncContextManager[ManagedPortableAdministration]]
_RUNTIME_ERRORS = (ManagedCatalogUnavailable, ManagedConnectorNotFound, PortableRuntimeConflict, PortableRuntimeUnavailable)
_REVIEW = TypeAdapter(WaitingForUser)
_REVIEW_FIELDS = {
    "connector_id", "connector_name", "active_revision_id", "expires_at", "configuration_fields",
}


@with_config(ConfigDict(extra="forbid", hide_input_in_errors=True))
class _Action(TypedDict):
    action: Literal["review", "save", "publish"]
    setup_id: UUID
    connector_id: NotRequired[UUID]
    active_revision_id: NotRequired[UUID]
    configuration: NotRequired[ConfigurationInput]


_ACTION = TypeAdapter(_Action)


def _response(status: str, **fields: Any) -> ToolResult:
    return ToolResult(content=[], structured_content={"status": status, **fields})


def _confirmed(status: Literal["ready", "published"], connector_id: UUID, revision_id: UUID) -> ToolResult:
    return _response(status, connector_id=str(connector_id), active_revision_id=str(revision_id))


class _SetupActionTool(Tool):
    _setup: PortableSetupService = PrivateAttr()
    _administration: Administration = PrivateAttr()

    def __init__(
        self, access: PortableDraftAccess, setup: PortableSetupService, administration: Administration,
    ) -> None:
        async def authorize(context: AuthContext) -> bool:
            return setup_app_available() and await access.authorize_resource(context)

        super().__init__(
            name="connector_setup_action", description="Review, save or publish a portable connector setup in the setup app.",
            parameters=_ACTION.json_schema(), auth=authorize,
            meta={"ui": app_config_to_meta_dict(AppConfig(visibility=["app"]))},
        )
        self._setup = setup
        self._administration = administration

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            request = _ACTION.validate_python(arguments)
        except ValidationError:
            raise ToolError("Invalid setup action arguments.") from None
        if request["action"] != "save" and "configuration" in request:
            raise ToolError("Only save accepts settings.")
        current = await self._setup.status_by_id(request["setup_id"])
        if isinstance(current, SetupFailure):
            raise ToolError("Setup unavailable. Review the setup in the browser.")
        if isinstance(current, NeedsAttention):
            return _response("needs_attention", reason=current.reason)
        if isinstance(current, WaitingForUser):
            return await self._pending(request, current)
        return await self._approved(request, current)

    async def _pending(self, request: _Action, current: WaitingForUser) -> ToolResult:
        if request["action"] == "review":
            fields = _REVIEW.dump_python(current, mode="json", include=_REVIEW_FIELDS)
            targets = TargetReviewFields.model_validate(TARGETS.reviews(current.targets))
            fields.update(targets.model_dump(mode="json"))
            settings = {
                field.name: current.configuration[field.name]
                for field in current.configuration_fields if field.name in current.configuration
            }
            return ToolResult(
                content=[], structured_content={"status": "waiting_for_user", **fields},
                meta={"umbod/configuration": settings},
            )
        if request["action"] != "save" or current.targets or not current.needs_configuration:
            raise ToolError("Complete this setup in the browser before publishing.")
        if request.get("connector_id") != current.connector_id or request.get("active_revision_id") != current.active_revision_id:
            raise ToolError("Review the current connector and revision before saving.")
        if "configuration" not in request:
            raise ToolError("Provide settings to save.")
        return await self._save(current, request["configuration"])

    async def _approved(self, request: _Action, current: Ready) -> ToolResult:
        revision_id = current.active_revision_id
        if request["action"] == "review":
            return _confirmed("ready", current.connector_id, revision_id)
        if request["action"] != "publish" or request.get("connector_id") != current.connector_id or request.get("active_revision_id") != revision_id:
            raise ToolError("Review the approved connector and revision before publishing.")
        try:
            async with self._administration() as administration:
                await administration.publish_setup(current.connector_id, current.setup_id, revision_id)
        except _RUNTIME_ERRORS:
            raise ToolError("Publication not confirmed. Review the connector in the browser.") from None
        return _confirmed("published", current.connector_id, revision_id)

    async def _save(self, current: WaitingForUser, configuration: dict[str, str]) -> ToolResult:
        try:
            async with self._administration() as administration:
                result = await self._setup.approve(current.setup_id, {}, configuration, administration.check_settings)
        except _RUNTIME_ERRORS:
            raise ToolError("Settings validation unavailable. Try again later.") from None
        if isinstance(result, SetupFailure):
            if result.code == "unavailable":
                raise ToolError("Settings validation unavailable. Try again later.")
            if result.code == "write_unconfirmed":
                raise ToolError("Save not confirmed. Review setup status before retrying.")
            if result.code == "configuration_failed":
                raise ToolError("Settings rejected. Correct the settings and save again.")
        if isinstance(result, NeedsAttention):
            return _response("needs_attention", reason=result.reason)
        if not isinstance(result, Ready):
            raise ToolError("Settings not confirmed. Check the configuration in the browser.")
        return _confirmed("ready", result.connector_id, result.active_revision_id)


def register_setup_actions(
    registrar: McpObservedToolRegistrar, access: PortableDraftAccess,
    setup: PortableSetupService, administration: Administration,
) -> None:
    registrar.register_tool(
        _SetupActionTool(access, setup, administration),
        result_is_error=tool_result_is_error, operation_names=frozenset(),
    )
