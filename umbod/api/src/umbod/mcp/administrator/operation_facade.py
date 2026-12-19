from collections.abc import Iterator
from contextlib import contextmanager
from typing import assert_never

from fastmcp.server.dependencies import get_context
from mcp.types import InputRequiredResult
from pydantic.json_schema import SkipJsonSchema

from umbod.core.administrator import (
    AdministratorAccessDenied,
    AdministratorChanges,
    AdministratorDiscovery,
    AdministratorInspection,
)
from umbod.core.administrator.connector_configuration import (
    AdministratorPrincipal,
    ConfigurationRejected,
    ConfigurationResult,
    ConnectorConfigurableState,
)
from umbod.core.administrator.models import InventoryReference, PortableReference
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.filesystem.errors import (
    PolicyConflict,
    PolicyRevisionConflict,
    PolicyUnavailable,
)
from umbod.core.filesystem.namespaces import (
    NamespaceWriteResult,
    SharedNamespaceView,
    UnknownNamespaceGroup,
)
from umbod.core.groups.models import RegisterGroupMetadata, UpdateGroupMetadata
from umbod.core.mcp_registry import RegistrySearch, RegistryUnavailable
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.mcp.responses.progress import (
    operation_completed,
    operation_rejected_before_work,
    operation_started,
)
from umbod.mcp.tools.errors import BuiltinToolAuthorizationDenied, BuiltinToolRejected, operation_rejected

from . import operation_inputs as inputs
from . import operation_results as results
from .connector_configuration.errors import configuration_rejection_error
from .group_operations import AdministratorGroupOperations
from .internal_exposure import InternalExposureOperations
from .personal_tools import PersonalToolOperations
from .portable import PortableOperations
from .principal import current_administrator_principal
from .publication import PublicationOperations, publication_blocked


def _configuration(result: ConfigurationResult) -> ConnectorConfigurableState:
    if isinstance(result, ConfigurationRejected):
        rejection = configuration_rejection_error(result)
        issues = tuple(
            issue.model_copy(
                update={
                    "field": "request.connector.connector_id"
                    if issue.field == "connector_id"
                    else f"request.{issue.field}",
                }
            )
            for issue in rejection.details.issues
        )
        raise BuiltinToolRejected(
            rejection.details.message,
            details=rejection.details.model_copy(update={"issues": issues}),
            retry=rejection.retry,
        )
    return result.state


def _namespace_written(result: NamespaceWriteResult) -> SharedNamespaceView:
    if isinstance(result, UnknownNamespaceGroup):
        raise operation_rejected(
            "namespace_invalid",
            "Check the namespace name and registered group assignments.",
            RetryAdvice.AFTER_CORRECTION,
        )
    return result


class AdministratorOperationFacade:
    def __init__(
        self,
        discovery: AdministratorDiscovery,
        inspection: AdministratorInspection,
        changes: AdministratorChanges,
        group_operations: AdministratorGroupOperations,
        membership_claim: str,
        portable: PortableOperations,
        personal: PersonalToolOperations,
        internal: InternalExposureOperations,
        publication: PublicationOperations,
    ) -> None:
        self._discovery = discovery
        self._inspection = inspection
        self._changes = changes
        self._group_operations = group_operations
        self._membership_claim = membership_claim
        self._portable = portable
        self._personal = personal
        self._internal = internal
        self._publication = publication

    @contextmanager
    def _operation(self) -> Iterator[AdministratorPrincipal]:
        principal = current_administrator_principal(self._membership_claim)
        operation_started()
        try:
            yield principal
        except AdministratorAccessDenied:
            operation_rejected_before_work()
            message = "Administrator membership is required."
            raise BuiltinToolAuthorizationDenied(
                message,
                details=ToolErrorDetails(
                    code="administrator_access_denied", message=message, issues=()
                ),
            ) from None
        except ManagedCatalogUnavailable:
            raise operation_rejected(
                "portable_catalog_unavailable",
                "The portable catalog is temporarily unavailable. Inspect connector inventory again before applying changes.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None
        except PolicyRevisionConflict:
            raise operation_rejected(
                "namespace_revision_conflict",
                "The namespace changed. List namespaces again and reconcile the latest revisions before updating.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except PolicyConflict:
            raise operation_rejected(
                "namespace_conflict",
                "The namespace change conflicts with existing state. List namespaces before trying again.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except PolicyUnavailable:
            raise operation_rejected(
                "namespace_unavailable",
                "Shared namespace policy is unavailable.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None

    async def admin_discover(
        self, request: inputs.DiscoverOperation
    ) -> results.DiscoverResult:
        with self._operation() as principal:
            match request:
                case inputs.ListConnectors():
                    payload = await self._discovery.list_connectors(principal)
                    operation_completed()
                    return results.ConnectorList(
                        operation=request.operation, result=payload
                    )
                case inputs.ListGroups():
                    groups = await self._discovery.list_groups(principal)
                    operation_completed()
                    return results.GroupList(operation=request.operation, result=groups)
                case inputs.ListPermissionTargets():
                    targets = await self._discovery.list_permission_targets(principal)
                    operation_completed()
                    return results.PermissionTargets(
                        operation=request.operation, result=targets
                    )
                case inputs.SearchMcpRegistry():
                    page = await self._discovery.search_mcp_registry(
                        principal, RegistrySearch(term=request.term, limit=request.limit, cursor=request.cursor)
                    )
                    if isinstance(page, RegistryUnavailable):
                        raise operation_rejected(
                            "mcp_registry_unavailable",
                            "The public MCP registry is unavailable. Check registry availability before repeating the search.",
                            RetryAdvice.INSPECT_BEFORE_RETRY,
                        )
                    operation_completed()
                    return results.RegistryMatches(operation=request.operation, result=page)
                case inputs.SearchUsers():
                    users = await self._discovery.search_users(principal, request)
                    operation_completed()
                    return results.UserMatches(
                        operation=request.operation, result=users
                    )
                case inputs.ListNamespaces():
                    namespaces = await self._discovery.list_namespaces(principal)
                    operation_completed()
                    return results.NamespaceList(
                        operation=request.operation, result=namespaces
                    )
            assert_never(request)

    async def admin_inspect(
        self, request: inputs.InspectOperation
    ) -> results.InspectResult:
        with self._operation() as principal:
            match request:
                case inputs.ReadInternalExposure():
                    exposure = await self._internal.read(principal, request.provider)
                    operation_completed()
                    return results.InternalExposureRead(operation=request.operation, result=exposure)
                case inputs.ReadPersonalTools():
                    review = await self._personal.review(principal, request)
                    operation_completed()
                    return results.PersonalToolsReviewed(operation=request.operation, result=review)
                case inputs.ReadConnector():
                    state = await self._inspect_connector(principal, request.connector)
                    operation_completed()
                    return results.ConnectorConfiguration(operation=request.operation, result=state)
                case inputs.ReadGroupPermissions():
                    if request.resource_kind == "legacy":
                        grants = await self._inspection.read_group_permissions(
                            principal, request.group_id
                        )
                    else:
                        grants = await self._inspection.read_group_grants(
                            principal, request.group_id, request.resource_kind
                        )
                    operation_completed()
                    return results.GroupPermissions(
                        operation=request.operation, result=grants
                    )
            assert_never(request)

    async def _inspect_connector(
        self, principal: AdministratorPrincipal, connector: InventoryReference,
    ) -> results.InspectedConnector | results.PortableState:
        if isinstance(connector, PortableReference):
            return await self._portable.inspect(principal, connector)
        state = _configuration(await self._inspection.read_connector_configuration(principal, connector))
        return await self._publication.inspect(state)

    async def _check_publication(
        self, principal: AdministratorPrincipal, request: inputs.SetConnectorPublication,
    ) -> None:
        connector = request.connector
        if request.publication_state == "published":
            current = await self._inspect_connector(principal, connector)
            if not current.can_publish:
                raise publication_blocked(current.diagnostic)
        elif isinstance(connector, PortableReference):
            await self._portable.inspect(principal, connector)
        else:
            _configuration(await self._inspection.read_connector_configuration(principal, connector))

    async def _publish(
        self, principal: AdministratorPrincipal, request: inputs.SetConnectorPublication,
    ) -> results.PublicationChanged | InputRequiredResult:
        connector = request.connector
        operation_rejected_before_work()
        if get_context().request_state is None:
            await self._check_publication(principal, request)
        approved = await self._publication.confirm(principal, request)
        if isinstance(approved, InputRequiredResult):
            return approved
        if isinstance(connector, PortableReference):
            state = await self._portable.publish(approved, connector, request.publication_state)
        else:
            await self._publication.apply(connector, request.publication_state)
            state = await self._inspect_connector(approved, connector)
        if state.publication_state != request.publication_state:
            raise publication_blocked("publication state changed")
        operation_completed()
        return results.PublicationChanged(operation=request.operation, result=state)

    async def _update_connector(
        self, principal: AdministratorPrincipal, request: inputs.UpdateConnector,
    ) -> results.ConnectorUpdated:
        if isinstance(request.connector, PortableReference):
            state = await self._portable.update(principal, request.connector, request.desired_state)
        else:
            state = _configuration(
                await self._changes.update_connector_configuration(principal, request.connector, request.desired_state)
            )
        operation_completed()
        return results.ConnectorUpdated(operation=request.operation, result=state)

    async def admin_apply(
        self, request: inputs.ApplyOperation,
    ) -> results.ApplyResult | SkipJsonSchema[InputRequiredResult]:
        with self._operation() as principal:
            match request:
                case inputs.UpdateInternalExposure():
                    exposure = await self._internal.update(principal, request)
                    operation_completed()
                    return results.InternalExposureUpdated(operation=request.operation, result=exposure)
                case inputs.UpdatePersonalTools():
                    updated = await self._personal.activate(principal, request)
                    operation_completed()
                    return results.PersonalToolsUpdated(operation=request.operation, result=updated)
                case inputs.SetConnectorPublication():
                    return await self._publish(principal, request)
                case inputs.UpdateConnector():
                    return await self._update_connector(principal, request)
                case inputs.UpdateGroupPermissions():
                    change = await self._changes.update_group_permissions(
                        principal, request
                    )
                    if change.status == "rejected":
                        raise operation_rejected(
                            "group_permission_update_rejected",
                            "The group permission patch was rejected. Check assignable targets and the exact grant keys.",
                            RetryAdvice.AFTER_CORRECTION,
                        )
                    operation_completed()
                    return results.PermissionsUpdated(
                        operation=request.operation,
                        result=results.AppliedGroupPermissions(
                            group_id=change.group_id
                        ),
                    )
                case inputs.CreateGroup():
                    group = await self._group_operations.create(
                        principal,
                        RegisterGroupMetadata(group_id=request.group_id, label=request.label, description=request.description),
                    )
                    operation_completed()
                    return results.GroupCreated(operation=request.operation, result=group)
                case inputs.UpdateGroup():
                    group = await self._group_operations.update(
                        principal, request.group_id,
                        UpdateGroupMetadata(label=request.label, description=request.description, expected_revision=request.expected_revision),
                    )
                    operation_completed()
                    return results.GroupUpdated(operation=request.operation, result=group)
                case inputs.DeleteGroup():
                    deletion = await self._group_operations.delete(principal, request.group_id, request.expected_revision)
                    if isinstance(deletion, InputRequiredResult):
                        return deletion
                    operation_completed()
                    return results.GroupDeleted(
                        operation=request.operation,
                        result=results.DeletedGroup(group_id=request.group_id, deleted=True),
                    )
                case inputs.CreateNamespace():
                    namespace = _namespace_written(
                        await self._changes.create_namespace(principal, request.namespace)
                    )
                    operation_completed()
                    return results.NamespaceCreated(
                        operation=request.operation, result=namespace
                    )
                case inputs.UpdateNamespace():
                    namespace = _namespace_written(
                        await self._changes.update_namespace(
                            principal, request.namespace_id, request.namespace
                        )
                    )
                    operation_completed()
                    return results.NamespaceUpdated(
                        operation=request.operation, result=namespace
                    )
            assert_never(request)
