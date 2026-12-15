from collections.abc import Callable, Mapping
from inspect import Signature, isawaitable, iscoroutinefunction, signature
from typing import Any

from starlette.concurrency import run_in_threadpool

from umbod.core.capabilities import (
    CapabilityActivation,
    CapabilityAvailability,
    CapabilityIdentity,
    CapabilityPermissionPolicy,
    ConnectorStoreCapabilityPublication,
    UnrestrictedCapabilityPermissionPolicy,
)
from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.connectors.native.capabilities import NativeCapabilityReadiness
from umbod.core.invocation import ConnectorInvocationDenied
from umbod.core.publishing import ConnectorPublishingStore
from umbod.proxies import Model


class NativeCapabilityAccess:
    def __init__(
        self,
        schemas: Mapping[str, type[Model]],
        configurations: ConnectorCurrentConfigurationStore,
        publications: ConnectorPublishingStore,
        discovery_activation: CapabilityActivation,
        execution_activation: CapabilityActivation,
        permissions: CapabilityPermissionPolicy,
    ) -> None:
        publication = ConnectorStoreCapabilityPublication("native", publications)
        readiness = NativeCapabilityReadiness(schemas, configurations)
        self.discovery = CapabilityAvailability(
            publication, discovery_activation, readiness, UnrestrictedCapabilityPermissionPolicy(),
        )
        self.execution = CapabilityAvailability(publication, execution_activation, readiness, permissions)

    async def admit(self, identity: CapabilityIdentity) -> None:
        try:
            if await self.execution.is_available(identity):
                return
        except Exception:
            raise ConnectorInvocationDenied("Connector invocation denied") from None
        raise ConnectorInvocationDenied("Connector invocation denied")

    def guarded(self, identity: CapabilityIdentity, operation: Callable[..., Any]) -> Callable[..., Any]:
        async def invoke(*args: Any, **kwargs: Any) -> Any:
            await self.admit(identity)
            if iscoroutinefunction(operation):
                return await operation(*args, **kwargs)
            result = await run_in_threadpool(operation, *args, **kwargs)
            return await result if isawaitable(result) else result

        parameters = signature(operation)
        invoke.__name__ = getattr(operation, "__name__", "invoke_connector_capability")
        invoke.__signature__ = parameters
        invoke.__annotations__ = {
            name: parameter.annotation for name, parameter in parameters.parameters.items()
            if parameter.annotation is not Signature.empty
        }
        if parameters.return_annotation is not Signature.empty:
            invoke.__annotations__["return"] = parameters.return_annotation
        return invoke
