from typing import Any
import pytest
from fastmcp import Client
from pydantic import Field
from tests.mcp_fixtures import build_test_mcp
from umbod.mcp.signals.capabilities import McpCapabilityCompleted
from tests.umbod.mcp.connectors.native.prompt_resource_support import (
    KnowledgeBaseConfiguration,
    KNOWLEDGE_BASE_REGISTRATION,
    RESOURCE_PARAMETERS_SCHEMA,
    PromptMapping,
    RuntimeOptions,
    enable_prompt_and_resource_activations,
    prompt_resource_runtime,
    prompt_mapping,
    resource_mapping,
    configure_connector,
    publish_connector,
)

SUPPORT_DOCS_REGISTRATION: dict[str, Any] = {'id': 'support_docs', 'display_name': 'Support Docs', 'capability_description': 'Access connector capabilities.', 'description': 'Connects to support documentation', 'configuration_schema': KnowledgeBaseConfiguration}
DEFAULT_FIELD_PARAMETERS_SCHEMA: dict[str, Any] = {'properties': {'article_id': {'description': 'Default field article ID.', 'type': 'string'}}, 'required': ['article_id'], 'type': 'object'}
@pytest.mark.asyncio
async def test_published_configured_connector_prompt_can_be_requested(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level('INFO', logger='umbod.structured')
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[prompt_mapping('knowledge_base', 'summarize_article')]))
    await configure_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    completions: list[McpCapabilityCompleted] = []
    mcp.invocation_signals.capability_completed.connect('test.capture', completions.append)
    async with Client(mcp) as client:
        prompt = await client.get_prompt('knowledge_base_summarize_article', {'article_id': 'a-123'})
    assert prompt.messages[0].content.text == 'Summarize article a-123'
    assert [event.method for event in completions] == ['prompts/get']
    assert [event.outcome for event in completions] == ['success']
    records = [record for record in caplog.records if record.getMessage() == 'mcp capability operation completed']
    assert len(records) == 1
    assert 'a-123' not in str(records[0].structured_attributes)
    assert 'knowledge_base_summarize_article' not in str(records[0].structured_attributes)

@pytest.mark.parametrize('mapping_factory_name', ['annotated', 'metadata'])
@pytest.mark.asyncio
async def test_published_configured_connector_prompt_exposes_description_and_arguments(mapping_factory_name: str) -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[prompt_mapping('knowledge_base', 'summarize_article', annotated=mapping_factory_name == 'annotated')]))
    await configure_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        prompts = await client.list_prompts()
    prompt = next((prompt for prompt in prompts if prompt.name == 'knowledge_base_summarize_article'))
    assert 'summarize_article' not in {item.name for item in prompts}
    assert prompt.description == 'Create a summary prompt for a knowledge base article.'
    assert prompt.arguments is not None
    assert prompt.arguments[0].name == 'article_id'
    assert 'Knowledge base article ID.' in str(prompt.arguments[0].description)

@pytest.mark.asyncio
async def test_published_configured_connector_prompt_exposes_default_field_argument_description() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[_default_field_prompt_mapping('knowledge_base', 'summarize_article')]))
    await configure_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        prompts = await client.list_prompts()
    prompt = next((prompt for prompt in prompts if prompt.name == 'knowledge_base_summarize_article'))
    assert prompt.arguments is not None
    assert prompt.arguments[0].name == 'article_id'
    assert 'Default field article ID.' in str(prompt.arguments[0].description)

@pytest.mark.asyncio
async def test_published_configured_connector_resource_template_exposes_metadata() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}')]))
    await configure_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        templates = await client.list_resource_templates()
    template = next((template for template in templates if template.uri_template == 'kb://articles/{article_id}'))
    assert template.name == 'knowledge_base_article'
    assert template.description == 'Read a knowledge base article.'
    assert template.meta is not None
    assert template.meta['connector'] == {'parameters': RESOURCE_PARAMETERS_SCHEMA}

@pytest.mark.asyncio
async def test_published_configured_connector_resource_can_be_read(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level('INFO', logger='umbod.structured')
    runtime = prompt_resource_runtime(RuntimeOptions(resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}')]))
    await configure_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    completions: list[McpCapabilityCompleted] = []
    mcp.invocation_signals.capability_completed.connect('test.capture', completions.append)
    async with Client(mcp) as client:
        resources = await client.read_resource('kb://articles/a-123')
    assert resources[0].text == 'Article a-123'
    assert [event.method for event in completions] == ['resources/read']
    assert [event.outcome for event in completions] == ['success']
    records = [record for record in caplog.records if record.getMessage() == 'mcp capability operation completed']
    assert len(records) == 1
    assert 'a-123' not in str(records[0].structured_attributes)
    assert 'kb://articles/' not in str(records[0].structured_attributes)

@pytest.mark.asyncio
async def test_same_declared_prompt_name_from_multiple_connectors_is_exposed_with_unique_prefixes() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(connector_registrations=[KNOWLEDGE_BASE_REGISTRATION, SUPPORT_DOCS_REGISTRATION], prompt_mappings=[prompt_mapping('knowledge_base', 'summarize'), prompt_mapping('support_docs', 'summarize')]))
    await configure_connector(runtime, 'knowledge_base')
    await configure_connector(runtime, 'support_docs')
    await publish_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'support_docs')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        prompts = await client.list_prompts()
    prompt_names = [prompt.name for prompt in prompts]
    assert 'knowledge_base_summarize' in prompt_names
    assert 'support_docs_summarize' in prompt_names
    assert 'summarize' not in prompt_names

@pytest.mark.asyncio
async def test_unpublished_connector_prompts_and_resources_are_hidden() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[prompt_mapping('knowledge_base', 'summarize_article')], resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}')]))
    await configure_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    async with Client(mcp) as client:
        prompts = await client.list_prompts()
        templates = await client.list_resource_templates()
    assert 'knowledge_base_summarize_article' not in [prompt.name for prompt in prompts]
    assert 'kb://articles/{article_id}' not in [template.uri_template for template in templates]

@pytest.mark.asyncio
async def test_unconfigured_connector_prompts_and_resources_are_hidden() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[prompt_mapping('knowledge_base', 'summarize_article')], resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}')]))
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    async with Client(mcp) as client:
        prompts = await client.list_prompts()
        templates = await client.list_resource_templates()
    assert 'knowledge_base_summarize_article' not in [prompt.name for prompt in prompts]
    assert 'kb://articles/{article_id}' not in [template.uri_template for template in templates]

@pytest.mark.asyncio
async def test_connector_prompts_and_resources_do_not_require_tool_activation_or_group_tool_permission() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[prompt_mapping('knowledge_base', 'summarize_article')], resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}')]))
    await configure_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime, connector_tool_runtime_state_store=None)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        prompts = await client.list_prompts()
        templates = await client.list_resource_templates()
    assert 'knowledge_base_summarize_article' in [prompt.name for prompt in prompts]
    assert 'kb://articles/{article_id}' in [template.uri_template for template in templates]

@pytest.mark.asyncio
async def test_publishing_state_changes_are_reflected_without_rebuilding_mcp_server() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(prompt_mappings=[prompt_mapping('knowledge_base', 'summarize_article')], resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}')]))
    await configure_connector(runtime, 'knowledge_base')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        prompts_before = await client.list_prompts()
        templates_before = await client.list_resource_templates()
        await publish_connector(runtime, 'knowledge_base')
        prompts_after_publish = await client.list_prompts()
        templates_after_publish = await client.list_resource_templates()
        assert runtime.connector_publishing_store is not None
        await runtime.connector_publishing_store.unpublish_connector('knowledge_base')
        prompts_after_unpublish = await client.list_prompts()
        templates_after_unpublish = await client.list_resource_templates()
    assert 'knowledge_base_summarize_article' not in [prompt.name for prompt in prompts_before]
    assert 'kb://articles/{article_id}' not in [template.uri_template for template in templates_before]
    assert 'knowledge_base_summarize_article' in [prompt.name for prompt in prompts_after_publish]
    assert 'kb://articles/{article_id}' in [template.uri_template for template in templates_after_publish]
    assert 'knowledge_base_summarize_article' not in [prompt.name for prompt in prompts_after_unpublish]
    assert 'kb://articles/{article_id}' not in [template.uri_template for template in templates_after_unpublish]

@pytest.mark.asyncio
async def test_duplicate_resource_templates_are_not_exposed_for_multiple_connectors() -> None:
    runtime = prompt_resource_runtime(RuntimeOptions(connector_registrations=[KNOWLEDGE_BASE_REGISTRATION, SUPPORT_DOCS_REGISTRATION], resource_mappings=[resource_mapping('knowledge_base', 'kb://articles/{article_id}'), resource_mapping('support_docs', 'kb://articles/{article_id}')]))
    await configure_connector(runtime, 'knowledge_base')
    await configure_connector(runtime, 'support_docs')
    await publish_connector(runtime, 'knowledge_base')
    await publish_connector(runtime, 'support_docs')
    mcp = await build_test_mcp(connector_runtime=runtime)
    await enable_prompt_and_resource_activations(mcp, runtime)
    async with Client(mcp) as client:
        templates = await client.list_resource_templates()
    assert [template.uri_template for template in templates].count('kb://articles/{article_id}') == 1

def _default_field_prompt_mapping(connector_id: str, name: str) -> PromptMapping:

    def operation(article_id: str=Field(description='Default field article ID.')) -> str:
        return f'Summarize article {article_id}'
    return PromptMapping(connector_id=connector_id, name=name, operation=operation, parameters=DEFAULT_FIELD_PARAMETERS_SCHEMA)
