import pytest
from fastmcp import Client, FastMCP

from umbod.mcp.settings import MCPAppSettings, MCPSettings
from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.tool_exposure import provider_exposure, seed_provider_exposure
from umbod.core.persistence import PersistenceRuntime
from tests.umbod.mcp.connectors.native.test_mcp_connector_prompts_resources_acceptance import (
    RuntimeOptions,
    _configure,
    _enable_prompt_and_resource_activations,
    _prompt_mapping,
    _publish,
    _resource_mapping,
    _runtime,
)
from tests.umbod.mcp.connectors.native.tools.test_connector_tool_exposure_mode_acceptance import (
    ConnectorToolExposureMcpBuilder,
    InMemoryConnectorPublishingStore,
)
from tests.mcp_fixtures import build_test_mcp


@pytest.mark.asyncio
async def test_deferred_mode_leaves_connector_prompts_and_resources_independently_exposed() -> None:
    runtime = _runtime(
        RuntimeOptions(
            prompt_mappings=[_prompt_mapping("knowledge_base", "summarize_article")],
            resource_mappings=[_resource_mapping("knowledge_base", "kb://articles/{article_id}")],
        )
    )
    await _configure(runtime, "knowledge_base")
    await _publish(runtime, "knowledge_base")
    settings = MCPAppSettings(
        mcp=MCPSettings(auth_mode="none", _env_file=None),
        _env_file=None,
    )
    mcp = await build_test_mcp(
        settings, connector_runtime=runtime, provider_exposure=provider_exposure("deferred", "knowledge_base"),
    )
    await _enable_prompt_and_resource_activations(mcp, runtime)

    async with Client(mcp) as client:
        prompts = await client.list_prompts()
        templates = await client.list_resource_templates()
        prompt = await client.get_prompt(
            "knowledge_base_summarize_article", {"article_id": "a-123"}
        )
        resource = await client.read_resource("kb://articles/a-123")

    assert "knowledge_base_summarize_article" in {item.name for item in prompts}
    assert "kb://articles/{article_id}" in {item.uri_template for item in templates}
    assert prompt.messages[0].content.text == "Summarize article a-123"
    assert resource[0].text == "Article a-123"


async def _build_exposure_mcp(
    persistence: PersistenceRuntime, builder: ConnectorToolExposureMcpBuilder
) -> FastMCP:
    configuration_store = await builder._configured_connector_store()
    publishing_store = InMemoryConnectorPublishingStore()
    await publishing_store.publish_connector("slack")
    return await build_test_mcp(
        builder._settings(),
        persistence=persistence,
        connector_registrations=[builder._connector_registration()],
        connector_configuration_store=configuration_store,
        connector_publishing_store=publishing_store,
        connector_tool_mappings=[builder._tool_mapping()],
        group_permission_runtime_state=builder._permissions,
    )


@pytest.mark.asyncio
async def test_reopened_server_reads_persisted_provider_exposure() -> None:
    builder = ConnectorToolExposureMcpBuilder()
    persistence = await prepared_inmemory_runtime()
    try:
        async with Client(await _build_exposure_mcp(persistence, builder)) as client:
            before = {tool.name for tool in await client.list_tools()}
        assert "slack_list_readable_channels" in before

        await seed_provider_exposure(persistence.database, provider_exposure("deferred", "slack"))

        async with Client(await _build_exposure_mcp(persistence, builder)) as client:
            after = {tool.name for tool in await client.list_tools()}
        assert {"search_tools", "execute_tool"}.issubset(after)
        assert "slack_list_readable_channels" not in after
    finally:
        await persistence.shutdown()
