from collections.abc import Mapping, Sequence
from typing import cast

from fastmcp import FastMCP
from pydantic import ConfigDict, Field, SkipValidation, field_validator
from umbod.mcp.proxies import Model
from umbod.proxies import Model as ConnectorConfigurationModel
from umbod.proxies import is_pydantic_model_class

from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionOverrideStore,
    SystemConnectorCapabilityDescriptionOverrideStore,
)
from umbod.core.publishing import (
    ConnectorPublishStateChangeSource,
    ConnectorPublishingStore,
)
from umbod.core.connectors.native.runtime.tools import ConnectorToolMapping
from umbod.core.capabilities.tools.names import PublicToolIdentity, validate_unique_public_tool_names

from umbod.mcp.connectors.native.tools.file_input import (
    DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES,
    uploaded_file_parameter_name,
)
from umbod.mcp.connectors.native.tools.infrastructure.dependencies import get_allowed_connector_tool_refs
from umbod.mcp.connectors.native.tools.infrastructure.client_notifications import (
    install_tool_list_changed_notifier,
)
from umbod.core.tool_exposure import ProviderExposureMap
from umbod.mcp.tools.exposure import DirectToolExposure, ProviderRouting, validate_provider_exposure
from umbod.mcp.connectors.native.tools.deployment_modes.direct import DirectConnectorToolDeploymentFactory
from umbod.mcp.connectors.native.tools.deployment_modes.codemode.tools import register_connector_code_mode_tool
from umbod.mcp.connectors.native.tools.deployment_modes.deferred.tools import register_connector_execute_tool
from umbod.mcp.connectors.native.tools.discovery.tools import register_connector_search_tool
from umbod.mcp.connectors.native.tools.discovery.search import InMemoryFuzzyConnectorToolSearch
from umbod.core.capabilities import CapabilityActivation, CapabilityPermissionPolicy
from umbod.core.connectors.native.capabilities import ConnectorToolRuntimeStateReader
from umbod.mcp.connectors.native.tools.invocation.errors import ConnectorToolErrorFormatter
from umbod.mcp.connectors.native.tools.runtime.registry import (
    ConnectorToolInvokerDependencies,
    RuntimeConnectorToolRegistry,
    create_connector_tool_invoker_factory,
)
from umbod.mcp.connectors.native.tools.definition.naming import _tool_name
from umbod.mcp.tools import McpToolRegistry
from umbod.mcp.signals import McpInvocationPublisher, McpSignals, McpToolIdentity, ToolInventoryObserved
from umbod.mcp.signals.execution import McpToolExecutionPipelineFactory


class ConnectorToolRegistrationOptions(Model):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        extra="forbid",
        frozen=True,
    )

    connector_registrations: Sequence[Mapping[str, object]] | None
    connector_configuration_store: SkipValidation[ConnectorCurrentConfigurationStore | None]
    connector_publishing_store: SkipValidation[ConnectorPublishingStore | None]
    connector_tool_mappings: SkipValidation[Sequence[ConnectorToolMapping] | None]
    capability_description_overrides: SkipValidation[ConnectorCapabilityDescriptionOverrideStore] = Field(
        default_factory=SystemConnectorCapabilityDescriptionOverrideStore
    )
    error_formatter: ConnectorToolErrorFormatter | None
    connector_tool_runtime_state_store: SkipValidation[ConnectorToolRuntimeStateReader]
    execution_activation: SkipValidation[CapabilityActivation]
    execution_permissions: SkipValidation[CapabilityPermissionPolicy]
    signals: SkipValidation[McpSignals]
    execution_pipelines: SkipValidation[McpToolExecutionPipelineFactory]
    provider_exposure: ProviderExposureMap = Field(default_factory=dict)
    connector_code_execution_timeout_seconds: float = 30.0
    maximum_uploaded_file_bytes: int = Field(
        default=DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES,
        gt=0,
    )

    @field_validator("connector_tool_runtime_state_store")
    @classmethod
    def validate_runtime_state_reader(
        cls, reader: ConnectorToolRuntimeStateReader,
    ) -> ConnectorToolRuntimeStateReader:
        if reader is None:
            raise ValueError("Native tool registration requires a runtime state reader")
        return reader


async def register_connector_tools(
    mcp: FastMCP,
    **registration_options: object,
) -> None:
    resolved_options = ConnectorToolRegistrationOptions.model_validate(
        _registration_option_data(registration_options)
    )
    if not _has_required_registration_options(resolved_options):
        return
    connector_tool_mappings = cast(
        Sequence[ConnectorToolMapping], resolved_options.connector_tool_mappings
    )
    routing = ProviderRouting(mcp, resolved_options.provider_exposure)
    direct_only = frozenset(
        f"connector:{mapping.connector_id}" for mapping in connector_tool_mappings
        if uploaded_file_parameter_name(mapping.operation) is not None
    )
    validate_provider_exposure(resolved_options.provider_exposure, direct_only)
    error_formatter = resolved_options.error_formatter or ConnectorToolErrorFormatter()
    client_notifier = install_tool_list_changed_notifier(mcp)
    deployment_factory = DirectConnectorToolDeploymentFactory(resolved_options.maximum_uploaded_file_bytes)

    async def admit_execution(identity: CapabilityIdentity) -> None:
        await registry.admit_execution(identity)

    exposure_strategy = deployment_factory.create_exposure_strategy(
        mcp,
        create_connector_tool_invoker_factory(
            ConnectorToolInvokerDependencies(
                error_formatter=error_formatter,
                execution_pipelines=resolved_options.execution_pipelines,
                execution_admission=admit_execution,
                connector_display_names=_connector_display_names(
                    cast(Sequence[Mapping[str, object]], resolved_options.connector_registrations)
                ),
            )
        ),
        client_notifier,
    )
    validate_unique_public_tool_names(
        tuple(
            PublicToolIdentity(
                connector_id=mapping.connector_id,
                tool_name_prefix=getattr(mapping, "tool_name_prefix", "")
                or mapping.connector_id,
                operation_name=mapping.operation_name,
            )
            for mapping in connector_tool_mappings
        )
    )
    resolved_options.signals.tool_inventory_observed.send(
        ToolInventoryObserved(
            tuple(
                McpToolIdentity(
                    tool_name=_tool_name(mapping),
                    connector_id=mapping.connector_id,
                    operation_name=mapping.operation_name,
                    connector_name=mapping.connector_id,
                )
                for mapping in connector_tool_mappings
            )
        )
    )
    registry = RuntimeConnectorToolRegistry(
        routing=routing,
        direct_only=direct_only,
        schemas=_valid_configuration_schemas(
            cast(Sequence[Mapping[str, object]], resolved_options.connector_registrations)
        ),
        connector_display_names=_connector_display_names(
            cast(Sequence[Mapping[str, object]], resolved_options.connector_registrations)
        ),
        connector_capability_descriptions=_connector_capability_descriptions(
            cast(Sequence[Mapping[str, object]], resolved_options.connector_registrations)
        ),
        connector_configuration_store=cast(
            ConnectorCurrentConfigurationStore, resolved_options.connector_configuration_store
        ),
        connector_publishing_store=cast(
            ConnectorPublishingStore, resolved_options.connector_publishing_store
        ),
        connector_tool_mappings=connector_tool_mappings,
        capability_description_overrides=cast(
            ConnectorCapabilityDescriptionOverrideStore, resolved_options.capability_description_overrides
        ),
        error_formatter=error_formatter,
        connector_tool_runtime_state_store=resolved_options.connector_tool_runtime_state_store,
        execution_pipelines=resolved_options.execution_pipelines,
        execution_authorization_scope=get_allowed_connector_tool_refs,
        execution_activation=resolved_options.execution_activation,
        execution_permissions=resolved_options.execution_permissions,
        client_notifier=client_notifier,
        exposure_strategy=exposure_strategy,
    )
    setattr(mcp, "connector_tool_registry", registry)
    native = {_tool_name(mapping): (mapping.connector_id, mapping.operation_name) for mapping in connector_tool_mappings}
    mcp.add_transform(DirectToolExposure(routing, native))
    _register_gateways(mcp, registry, resolved_options)
    await registry.reconcile_all()
    connector_publishing_store = resolved_options.connector_publishing_store
    if isinstance(connector_publishing_store, ConnectorPublishStateChangeSource):
        connector_publishing_store.subscribe_publish_state_changes(
            registry.handle_publish_state_changed
        )


def _register_gateways(
    mcp: FastMCP, registry: RuntimeConnectorToolRegistry, options: ConnectorToolRegistrationOptions,
) -> None:
    tools = McpToolRegistry(mcp)
    provider, registrar = tools.new_observed_provider(McpInvocationPublisher(options.signals))
    mcp.connector_tool_search = InMemoryFuzzyConnectorToolSearch()
    register_connector_search_tool(mcp, registrar, provider, registry.routing)
    register_connector_execute_tool(mcp, registrar)
    register_connector_code_mode_tool(mcp, registrar, registry, options.connector_code_execution_timeout_seconds)
    tools.mount(provider)


def _registration_option_data(registration_options: Mapping[str, object]) -> dict[str, object]:
    return {
        "connector_registrations": None,
        "connector_configuration_store": None,
        "connector_publishing_store": None,
        "connector_tool_mappings": None,
        "error_formatter": None,
        "connector_code_execution_timeout_seconds": 30.0,
        "maximum_uploaded_file_bytes": DEFAULT_MAXIMUM_UPLOADED_FILE_BYTES,
        **registration_options,
    }


def _has_required_registration_options(options: ConnectorToolRegistrationOptions) -> bool:
    return bool(
        options.connector_registrations is not None
        and options.connector_configuration_store is not None
        and options.connector_publishing_store is not None
        and options.connector_tool_mappings is not None
    )


def _connector_display_names(
    registrations: Sequence[Mapping[str, object]],
) -> dict[str, str]:
    return {
        connector_id: display_name
        for registration in registrations
        if isinstance((connector_id := registration.get("id")), str)
        and isinstance((display_name := registration.get("display_name")), str)
        and display_name
    }


def _connector_capability_descriptions(
    registrations: Sequence[Mapping[str, object]],
) -> dict[str, str]:
    return {
        connector_id: capability_description
        for registration in registrations
        if isinstance((connector_id := registration.get("id")), str)
        and isinstance(
            (capability_description := registration.get("capability_description")), str
        )
        and capability_description
    }


def _valid_configuration_schemas(
    registrations: Sequence[Mapping[str, object]],
) -> dict[str, type[ConnectorConfigurationModel]]:
    schemas: dict[str, type[ConnectorConfigurationModel]] = {}
    for registration in registrations:
        connector_id = registration.get("id")
        configuration_schema = registration.get("configuration_schema")
        if (
            isinstance(connector_id, str)
            and is_pydantic_model_class(configuration_schema)
        ):
            schemas[connector_id] = configuration_schema
    return schemas
