from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import ConfigDict, Field, SecretStr

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.proxies import Model


class KnowledgeBaseConfiguration(Model):
    model_config = ConfigDict(extra="forbid")
    workspace_name: str
    api_token: SecretStr


KNOWLEDGE_BASE_REGISTRATION: dict[str, Any] = {
    "id": "knowledge_base",
    "display_name": "Knowledge Base",
    "capability_description": "Access connector capabilities.",
    "description": "Connects to the company knowledge base",
    "configuration_schema": KnowledgeBaseConfiguration,
}


ARTICLE_PARAMETERS_SCHEMA: dict[str, Any] = {
    "properties": {
        "article_id": {"description": "Knowledge base article ID.", "type": "string"}
    },
    "required": ["article_id"],
    "type": "object",
}


RESOURCE_PARAMETERS_SCHEMA: dict[str, Any] = {
    "properties": {
        "article_id": {"description": "Knowledge base article ID.", "type": "string"}
    },
    "required": ["article_id"],
    "type": "object",
}


@dataclass(frozen=True)
class PromptMapping:
    connector_id: str
    name: str
    operation: Callable[..., str]
    description: str = "Create a summary prompt for a knowledge base article."
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceMapping:
    connector_id: str
    uri_template: str
    read_operation: Callable[..., str]
    name: str = "knowledge_base_article"
    description: str = "Read a knowledge base article."
    parameters: dict[str, Any] = field(default_factory=dict)

    def matches(self, uri: str) -> bool:
        template_parts = self.uri_template.split("/")
        uri_parts = uri.split("/")
        return len(template_parts) == len(uri_parts) and all(
            (
                template_part.startswith("{")
                and template_part.endswith("}")
                or template_part == uri_part
                for (template_part, uri_part) in zip(
                    template_parts, uri_parts, strict=True
                )
            )
        )

    def read(self, uri: str) -> str:
        return self.read_operation(**uri_arguments(self.uri_template, uri))


@dataclass(frozen=True)
class RuntimeOptions:
    connector_registrations: list[dict[str, Any]] | None = None
    prompt_mappings: list[PromptMapping] | None = None
    resource_mappings: list[ResourceMapping] | None = None


async def enable_prompt_and_resource_activations(
    mcp: FastMCP, runtime: ConnectorRuntime
) -> None:
    store = mcp.capability_activation_store
    for mapping in runtime.connector_prompt_mappings:
        await store.set_status(
            CapabilityRef(
                connector_kind="native",
                connector_id=mapping.connector_id,
                capability_kind="prompt",
                capability_key=mapping.name,
            ),
            ActivationStatus.ENABLED,
        )
    for mapping in runtime.connector_resource_mappings:
        await store.set_status(
            CapabilityRef(
                connector_kind="native",
                connector_id=mapping.connector_id,
                capability_kind="resource_template",
                capability_key=mapping.uri_template,
            ),
            ActivationStatus.ENABLED,
        )
    prompt_registry = getattr(mcp, "connector_prompt_registry", None)
    if prompt_registry is not None:
        await prompt_registry.reconcile_all()
    resource_registry = getattr(mcp, "connector_resource_registry", None)
    if resource_registry is not None:
        await resource_registry.reconcile_all()


def prompt_resource_runtime(options: RuntimeOptions) -> ConnectorRuntime:
    resolved_options = options
    return ConnectorRuntime(
        connector_registrations=resolved_options.connector_registrations
        or [KNOWLEDGE_BASE_REGISTRATION],
        connector_configuration_store=InMemoryConnectorCurrentConfigurationStore(),
        connector_publishing_store=ConnectorPublishingStoreService(
            create_inmemory_runtime().database, PUBLICATION_STATE_TABLE
        ),
        connector_tool_mappings=[],
        connector_prompt_mappings=resolved_options.prompt_mappings or [],
        connector_resource_mappings=resolved_options.resource_mappings or [],
    )


def prompt_mapping(
    connector_id: str, name: str, annotated: bool = True
) -> PromptMapping:
    if annotated:

        def operation(
            article_id: Annotated[str, Field(description="Knowledge base article ID.")],
        ) -> str:
            return f"Summarize article {article_id}"
    else:

        def operation(article_id: str) -> str:
            return f"Summarize article {article_id}"

    return PromptMapping(
        connector_id=connector_id,
        name=name,
        operation=operation,
        parameters=ARTICLE_PARAMETERS_SCHEMA,
    )


def resource_mapping(connector_id: str, uri_template: str) -> ResourceMapping:

    def read_operation(
        article_id: Annotated[str, Field(description="Knowledge base article ID.")],
    ) -> str:
        return f"Article {article_id}"

    return ResourceMapping(
        connector_id=connector_id,
        uri_template=uri_template,
        read_operation=read_operation,
        parameters=RESOURCE_PARAMETERS_SCHEMA,
    )


async def configure_connector(runtime: ConnectorRuntime, connector_id: str) -> None:
    if runtime.connector_configuration_store is None:
        raise RuntimeError("runtime has no configuration store")
    await runtime.connector_configuration_store.save_current_configuration(
        connector_id,
        KnowledgeBaseConfiguration(
            workspace_name="Acme", api_token=SecretStr("kb-valid")
        ),
    )


async def publish_connector(runtime: ConnectorRuntime, connector_id: str) -> None:
    if runtime.connector_publishing_store is None:
        raise RuntimeError("runtime has no publishing store")
    await runtime.connector_publishing_store.publish_connector(connector_id)


def uri_arguments(uri_template: str, uri: str) -> dict[str, str]:
    return {
        template_part[1:-1]: uri_part
        for (template_part, uri_part) in zip(
            uri_template.split("/"), uri.split("/"), strict=True
        )
        if template_part.startswith("{") and template_part.endswith("}")
    }
