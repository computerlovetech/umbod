import inspect
from contextlib import AsyncExitStack

from fastmcp import FastMCP
from pydantic import JsonValue, TypeAdapter

from umbod.core.connectors.openapi.execution import (
    MissingJsonBody,
    OpenApiExecutionResponse,
    OpenApiOperationInput,
    PresentJsonBody,
)
from umbod.core.connectors.openapi.stores import OpenApiConnectorStore
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, ConnectorLookupFailureContext, report_application_failure
from umbod.core.signals import SignalPublisher
from umbod.mcp.signals import McpToolExecutionPipelineFactory
from umbod.mcp.connectors.native.tools.deployment_modes.codemode import (
    OpenApiCodeModeExecutor,
    OpenApiCodeModeInvocation,
)
from umbod.mcp.connectors.openapi.execution_service_factory import OpenApiCapabilityExecutionServiceFactory
from umbod.mcp.connectors.openapi.ports import OpenApiExecutionServiceFactory
from umbod.mcp.connectors.openapi.deps import capture_openapi_permissions



def openapi_response_is_error(result: object) -> bool:
    return isinstance(result, OpenApiExecutionResponse) and result.status >= 400


async def _close_resource(resource: object) -> None:
    close = getattr(resource, 'aclose', None)
    if not callable(close):
        close = getattr(resource, 'close', None)
    if not callable(close):
        return
    result = close()
    if inspect.isawaitable(result):
        await result


class OpenApiCodeModeExecutionAdapter:
    def __init__(
        self,
        server: FastMCP,
        execution_pipelines: McpToolExecutionPipelineFactory,
        execution_services: OpenApiExecutionServiceFactory,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._application_failures = application_failures
        self._server = server
        self._execution_pipelines = execution_pipelines
        self._execution_services = execution_services

    async def execute(self, invocation: OpenApiCodeModeInvocation) -> JsonValue:
        async with AsyncExitStack() as store_scope, AsyncExitStack() as invocation_scope:
            permissions = await capture_openapi_permissions(self._server)
            invocation_scope.push_async_callback(_close_resource, permissions.reader)
            store = await self._server.openapi_connector_store_factory.create()
            store_scope.push_async_callback(_close_resource, store)
            client = self._server.openapi_outbound_http_client_factory.create()
            invocation_scope.push_async_callback(_close_resource, client)
            connector_name = await self._connector_display_name_or_id(store, invocation)
            execution_pipeline = self._execution_pipelines.create(connector_name, openapi_response_is_error)
            service = await self._execution_services.create(store, permissions.reader, client, execution_pipeline)
            operation_input = self._operation_input(invocation)
            result = await service.execute(operation_input, permissions.groups)
            return result.model_dump(mode='json')

    @staticmethod
    def _operation_input(invocation: OpenApiCodeModeInvocation) -> OpenApiOperationInput:
        body = TypeAdapter(MissingJsonBody | PresentJsonBody).validate_python(invocation.body)
        return OpenApiOperationInput(
            connector_id=invocation.connector_id,
            operation_id=invocation.operation_id,
            path=invocation.path,
            query=invocation.query,
            headers=invocation.headers,
            body=body,
        )

    async def _connector_display_name_or_id(
        self, store: OpenApiConnectorStore, invocation: OpenApiCodeModeInvocation,
    ) -> str:
        try:
            connector = await store.get_connector(invocation.connector_id)
        except Exception as error:
            report_application_failure(
                self._application_failures, ApplicationFailureKind.CONNECTOR_LOOKUP, error,
                ConnectorLookupFailureContext(invocation.connector_id, invocation.operation_id),
            )
            return invocation.connector_id
        return connector.display_name


class OpenApiCodeModeExecutionAdapterFactory:
    def create(
        self,
        server: FastMCP,
        execution_pipelines: McpToolExecutionPipelineFactory,
        execution_services: OpenApiExecutionServiceFactory,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> OpenApiCodeModeExecutor:
        return OpenApiCodeModeExecutionAdapter(server, execution_pipelines, execution_services, application_failures).execute


def build_openapi_codemode_executor(
    server: FastMCP,
    execution_pipelines: McpToolExecutionPipelineFactory,
    application_failures: SignalPublisher[ApplicationFailure],
) -> OpenApiCodeModeExecutor:
    return OpenApiCodeModeExecutionAdapterFactory().create(
        server, execution_pipelines, OpenApiCapabilityExecutionServiceFactory(server), application_failures
    )
