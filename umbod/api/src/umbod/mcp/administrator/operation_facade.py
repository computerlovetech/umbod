from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from mcp.types import InputRequiredResult
from pydantic.json_schema import SkipJsonSchema

from umbod.core.administrator import AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.filesystem.errors import PolicyConflict, PolicyRevisionConflict, PolicyUnavailable
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.core.system_settings import SettingsPermissionDenied, SettingsStorageUnavailable
from umbod.mcp.responses.progress import handoff_notices, operation_completed, operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import BuiltinToolAuthorizationDenied, operation_rejected
from umbod.proxies import Model

from .envelopes import OperationResult
from .operations import APPLY, DISCOVER, INSPECT
from .principal import current_administrator_principal
from .registry import OperationRegistry
from .services import AdministratorServices


@dataclass(frozen=True, slots=True)
class AdministratorOperationFacade:
    services: AdministratorServices

    @contextmanager
    def _operation(self) -> Iterator[AdministratorPrincipal]:
        principal = current_administrator_principal(self.services.membership_claim)
        operation_started()
        try:
            yield principal
        except (AdministratorAccessDenied, SettingsPermissionDenied):
            operation_rejected_before_work()
            message = "Administrator membership is required."
            raise BuiltinToolAuthorizationDenied(
                message,
                details=ToolErrorDetails(
                    code="administrator_access_denied", message=message, issues=()
                ),
            ) from None
        except SettingsStorageUnavailable:
            raise operation_rejected(
                "settings_storage_unavailable",
                "Settings storage is unavailable. Inspect current settings before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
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

    async def _dispatch(self, registry: OperationRegistry, request: Model) -> OperationResult | InputRequiredResult:
        with self._operation() as principal:
            result = await registry.dispatch(self.services, principal, request)
            if not isinstance(result, InputRequiredResult) and not handoff_notices():
                operation_completed()
            return result

    async def admin_discover(self, request: DISCOVER.request_type) -> DISCOVER.response_type:
        return await self._dispatch(DISCOVER, request)

    async def admin_inspect(self, request: INSPECT.request_type) -> INSPECT.response_type:
        return await self._dispatch(INSPECT, request)

    async def admin_apply(self, request: APPLY.request_type) -> APPLY.response_type | SkipJsonSchema[InputRequiredResult]:
        return await self._dispatch(APPLY, request)
