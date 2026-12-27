import pytest
from fastmcp import Client, FastMCP

from umbod.mcp.settings import MCPAppSettings, MCPSettings
from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.persistence import PersistenceRuntime, TransactionMode
from umbod.core.system_settings.store import read_settings_in_session, save_settings_in_session
from umbod.core.tool_exposure import ExposureState, ProviderExposure
from tests.umbod.mcp.connectors.native.tools.test_connector_tool_exposure_mode_acceptance import ConnectorToolExposureMcpBuilder
from tests.mcp_fixtures import build_test_mcp
from tests.umbod.mcp.connectors.native.prompt_resource_support import (
    RuntimeOptions,
    configure_connector,
    enable_prompt_and_resource_activations,
    prompt_mapping,
    publish_connector,
    resource_mapping,
    prompt_resource_runtime,
)
from tests.umbod.mcp.connectors.native.tools.tool_support import InMemoryConnectorPublishingStore


@pytest.mark.asyncio
async def test_deferred_mode_leaves_connector_prompts_and_resources_independently_exposed() -> None:
    runtime = prompt_resource_runtime(
        RuntimeOptions(
            prompt_mappings=[prompt_mapping("knowledge_base", "summarize_article")],
            resource_mappings=[resource_mapping("knowledge_base", "kb://articles/{article_id}")],
        )
    )
    await configure_connector(runtime, "knowledge_base")
    await publish_connector(runtime, "knowledge_base")
    settings = MCPAppSettings(
        mcp=MCPSettings(auth_mode="none", tool_exposure_default_mode="deferred", _env_file=None),
        _env_file=None,
    )
    mcp = await build_test_mcp(
        settings, connector_runtime=runtime,
    )
    await enable_prompt_and_resource_activations(mcp, runtime)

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
async def test_reopened_server_ignores_legacy_base_and_uses_deployment_mode() -> None:
    builder = ConnectorToolExposureMcpBuilder()
    persistence = await prepared_inmemory_runtime()
    try:
        async with Client(await _build_exposure_mcp(persistence, builder)) as client:
            before = {tool.name for tool in await client.list_tools()}
        assert "slack_list_readable_channels" in before

        async with persistence.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            settings = await read_settings_in_session(session)
            legacy = ExposureState(revision=1, policy=ProviderExposure(mode="deferred"))
            await save_settings_in_session(session, settings.model_copy(update={"provider_exposure": {"connector:slack": legacy}}))

        async with Client(await _build_exposure_mcp(persistence, builder)) as client:
            assert {tool.name for tool in await client.list_tools()} == before

        async with Client(await _build_exposure_mcp(persistence, builder.in_codemode())) as client:
            after = {tool.name for tool in await client.list_tools()}
        assert after == {"search_tools", "execute_code"}
        assert "slack_list_readable_channels" not in after
    finally:
        await persistence.shutdown()
