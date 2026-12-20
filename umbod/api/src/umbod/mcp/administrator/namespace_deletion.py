import json
from dataclasses import dataclass
from typing import Literal, assert_never
from uuid import UUID

from mcp.types import InputRequiredResult
from pydantic import Field

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.filesystem.errors import PolicyRevisionConflict
from umbod.core.filesystem.namespaces import (
    DeleteSharedNamespace,
    NamespaceDeletionResult,
    NamespaceManagement,
    SharedNamespaceView,
)
from umbod.core.responses import RetryAdvice
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected

from .confirmation import CONFIRMATION_UNAVAILABLE_WITH_UI, AdministratorConfirmation


_CONFIRMATION = ConfirmationOperation(
    tool_name="admin_apply",
    purpose="admin_delete_namespace:v1",
    request_key="admin_delete_namespace_approval",
    nonce_prefix="admin-delete-namespace",
)


class DeleteNamespace(DeleteSharedNamespace):
    operation: Literal["delete_namespace"] = Field(
        description="Permanently delete an empty shared namespace after explicit human confirmation."
    )
    namespace_id: UUID = Field(description="Shared namespace UUID from list_namespaces, not its root node ID.")
    expected_revision: int = Field(strict=True, ge=1, description="Current revision from list_namespaces.")
    expected_root_revision: int = Field(strict=True, ge=1, description="Current root_revision from list_namespaces.")


def _reject(code: str, message: str) -> BuiltinToolRejected:
    operation_rejected_before_work()
    return operation_rejected(code, message, RetryAdvice.AFTER_CORRECTION)


def _missing() -> BuiltinToolRejected:
    return _reject("namespace_not_found", "Shared namespace not found. Check the UUID with list_namespaces.")


def _prompt(target: SharedNamespaceView) -> str:
    return (
        f"Permanently delete shared namespace {json.dumps(target.name, ensure_ascii=True)} "
        f"(UUID {target.id}, policy revision {target.revision}, root revision {target.root_revision})? "
        "Deletion requires an empty namespace with no active uploads. "
        "It removes the namespace root, its description and all group grants. This cannot be undone."
    )


@dataclass(frozen=True, slots=True)
class AdministratorNamespaceDeletion:
    access: AdministratorAccess
    namespaces: NamespaceManagement
    confirmation: AdministratorConfirmation

    async def _target(self, request: DeleteNamespace) -> SharedNamespaceView:
        for target in await self.namespaces.list():
            if target.id != request.namespace_id:
                continue
            if target.revision != request.expected_revision:
                raise _reject(
                    "namespace_revision_conflict",
                    "Namespace policy changed. Call list_namespaces and review the current revision and grants.",
                )
            if target.root_revision != request.expected_root_revision:
                raise _reject(
                    "namespace_root_revision_conflict",
                    "Namespace root changed. Call list_namespaces and review the description and root_revision.",
                )
            return target
        raise _missing()

    async def delete(
        self, principal: AdministratorPrincipal, request: DeleteNamespace,
    ) -> Literal[NamespaceDeletionResult.DELETED] | InputRequiredResult:
        self.access.require(principal)
        operation_rejected_before_work()
        target = await self._target(request)
        decision = await self.confirmation.require(
            principal, request, operation=_CONFIRMATION, prompt=_prompt(target),
            error_prefix="namespace_deletion",
            denial="Namespace deletion requires fresh human approval. The namespace was not deleted.",
            unavailable=CONFIRMATION_UNAVAILABLE_WITH_UI,
        )
        if isinstance(decision, InputRequiredResult):
            return decision
        command = DeleteSharedNamespace(
            expected_revision=request.expected_revision,
            expected_root_revision=request.expected_root_revision,
        )
        try:
            result = await self.namespaces.delete(request.namespace_id, command)
        except PolicyRevisionConflict:
            await self._target(request)
            raise
        match result:
            case NamespaceDeletionResult.DELETED:
                return result
            case NamespaceDeletionResult.NOT_FOUND:
                raise _missing()
            case NamespaceDeletionResult.NOT_EMPTY:
                raise _reject(
                    "namespace_not_empty",
                    "The namespace contains files or folders. Review its contents before requesting deletion again.",
                )
            case NamespaceDeletionResult.ACTIVE_UPLOADS:
                raise _reject(
                    "namespace_active_uploads",
                    "Wait for active uploads to finish or expire, then review the namespace contents.",
                )
        assert_never(result)
