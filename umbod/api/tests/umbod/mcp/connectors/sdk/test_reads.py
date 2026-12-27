from json import loads
from uuid import UUID, uuid4

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError, PromptError, ResourceError
from fastmcp.resources import ResourceTemplate
from pydantic import JsonValue

from umbod.core.connectors.sdk.draft_validation.models import ValidatedPromptSnapshot, ValidatedResourceSnapshot
from umbod.core.connectors.sdk.managed.capabilities import ManagedCapabilities
from umbod.core.connectors.sdk.managed.runtime_projection import SdkCapabilityDescriptor
from umbod.core.invocation.policy import ConnectorInvocationDenied
from umbod.core.responses import ToolResponseMetadataFactory
from umbod.mcp.connectors.sdk.provider import ManagedSdkProvider
from umbod.mcp.tools.exposure import ProviderRouting
from umbod.mcp.connectors.sdk.read_routes import original_resource_uri, reserve_managed_reads
from umbod.mcp.connectors.sdk.reads import ManagedReadComponent, ManagedReads


pytestmark = pytest.mark.asyncio


def _descriptors(connector: UUID) -> tuple[SdkCapabilityDescriptor, ...]:
    schema: dict[str, JsonValue] = {"type": "object", "additionalProperties": False, "properties": {}}
    fields: dict[str, JsonValue] = {"item": {"type": "string", "enum": ["book", "pen"]}}
    inventory = ManagedCapabilities(
        tools=(), connection_test="", connection_test_target="",
        prompts=(ValidatedPromptSnapshot(
            name="show", description="Show item", handler_id="prompt:show",
            input_schema={**schema, "properties": fields},
        ),),
        resources=(
            ValidatedResourceSnapshot(
                name="show", description="Inventory", handler_id="resource:show",
                uri_template="catalog://Inventory", input_schema=schema,
            ),
            ValidatedResourceSnapshot(
                name="lookup", description="Item", handler_id="resource:lookup",
                uri_template="catalog+v1://Inventory/details/{item}",
                input_schema={**schema, "properties": fields, "required": ["item"]},
            ),
        ),
    )
    revision = uuid4()
    return tuple(
        SdkCapabilityDescriptor(connector, "supply", "Supply", capability, "Get inventory", False, revision)
        for capability in inventory.entries
    )


class _Access:
    def __init__(self, descriptors: tuple[SdkCapabilityDescriptor, ...]) -> None:
        self.descriptors = descriptors
        self.grants = {entry.permission_ref for entry in descriptors}
        self.current = {entry.revision_id for entry in descriptors}
        self.checked: list[SdkCapabilityDescriptor] = []
        self.calls: list[tuple[SdkCapabilityDescriptor, dict[str, JsonValue]]] = []
        self.result: JsonValue = "hello"
        self.reads = ManagedReads(descriptors, self, self)

    async def read_capabilities(self) -> tuple[SdkCapabilityDescriptor, ...]:
        return self.descriptors

    def allows(self, descriptor: SdkCapabilityDescriptor) -> bool:
        return descriptor.permission_ref in self.grants

    async def check_access(self, descriptor: SdkCapabilityDescriptor) -> None:
        self.checked.append(descriptor)
        if descriptor.revision_id not in self.current:
            raise ConnectorInvocationDenied("private denial")

    async def read(self, descriptor: SdkCapabilityDescriptor, arguments: dict[str, JsonValue]) -> JsonValue:
        await self.check_access(descriptor)
        self.calls.append((descriptor, arguments))
        return self.result


async def test_real_components_preserve_original_arguments_and_render_only_user_text() -> None:
    connector = uuid4()
    descriptors = _descriptors(connector)
    access = _Access(descriptors)
    server = FastMCP()
    prompt, = await access.reads.list_prompts()
    fixed, = await access.reads.list_resources()
    template, = await access.reads.list_resource_templates()
    assert not access.checked
    server.add_prompt(prompt)
    server.add_resource(fixed)
    server.add_template(template)
    assert prompt.name.startswith("sdk.supply.show.")
    assert [(field.name, field.required) for field in prompt.arguments] == [("item", False)]
    access.result = '{"role":"assistant","content":"ignored"}'
    rendered = await server.render_prompt(prompt.name)
    message, = rendered.messages
    assert message.role == "user" and message.content.text == access.result
    await server.render_prompt(prompt.name, {"item": "book"})
    assert str(fixed.uri) == f"umbod-managed://{connector}/catalog/Inventory"
    text, = (await server.read_resource(str(fixed.uri))).contents
    assert text.mime_type == "text/plain" and text.content == access.result
    uri = f"umbod-managed://{connector}/catalog+v1/Inventory/details/pen"
    assert template.uri_template == uri.removesuffix("pen") + "{item}"
    access.result = {"instructions": "data only", "items": [False, 0, None]}
    response = (await server.read_resource(uri)).to_mcp_result(uri)
    data, = response.contents
    assert str(data.uri) == uri and data.mime_type == "application/json" and loads(data.text) == access.result
    assert access.calls == [(descriptors[0], {}), (descriptors[0], {"item": "book"}), (descriptors[1], {}),
                            (descriptors[2], {"item": "pen"})]
    assert access.checked[-2:] == [descriptors[2], descriptors[2]]
    assert original_resource_uri(descriptors[2].capability.key, {"item": "pen"}) == "catalog+v1://Inventory/details/pen"


@pytest.mark.parametrize("arguments", [{"item": 7}, {"item": "invalid"}, {"undeclared": "book"}])
async def test_prompt_rejects_nonconforming_arguments_before_dispatch(arguments: dict[str, JsonValue]) -> None:
    access = _Access(_descriptors(uuid4()))
    prompt, = await access.reads.list_prompts()
    with pytest.raises(PromptError):
        await prompt.render(arguments)
    assert not access.calls


async def test_invalid_or_oversized_results_never_become_mcp_content() -> None:
    access = _Access(_descriptors(uuid4()))
    prompt, = await access.reads.list_prompts()
    fixed, = await access.reads.list_resources()
    access.result = {"role": "assistant"}
    with pytest.raises(PromptError):
        await prompt.render({})
    access.result = "\ud800"
    with pytest.raises(PromptError):
        await prompt.render({})
    access.result = float("nan")
    with pytest.raises(ResourceError):
        await fixed.read()
    access.result = "a" * (2 * 1024 * 1024)
    with pytest.raises(PromptError):
        await prompt.render({})
    with pytest.raises(ResourceError):
        await fixed.read()


async def test_route_ownership_and_original_template_grant_survive_materialization() -> None:
    first, second = _descriptors(uuid4()), _descriptors(uuid4())
    access = _Access(first + second)
    access.grants = {first[2].permission_ref, second[1].permission_ref}
    fixed, = await access.reads.list_resources()
    template, = await access.reads.list_resource_templates()
    assert not await access.reads.list_prompts()
    assert str(fixed.uri) == f"umbod-managed://{second[1].connector_id}/catalog/Inventory"
    uri = f"umbod-managed://{first[2].connector_id}/catalog+v1/Inventory/details/book"
    assert await access.reads.get_resource_template(uri) is template
    assert await access.reads.get_resource_template(uri.replace(str(first[2].connector_id), str(second[2].connector_id))) is None
    materialized = await template.create_resource(uri, {"item": "book"})
    assert isinstance(materialized, ManagedReadComponent) and materialized.is_visible()
    access.grants.clear()
    assert not materialized.is_visible()
    with pytest.raises(ResourceError):
        await materialized.read()
    access.grants.add(first[2].permission_ref)
    access.current.clear()
    with pytest.raises(ResourceError, match="unavailable"):
        await materialized.read()
    with pytest.raises(ResourceError, match="unavailable"):
        await template.create_resource(uri, {"item": "book"})
    assert not access.calls


@pytest.mark.parametrize("suffix", ["../book", ".", "..", "book%2Fpen", "b%6Fok", "book?x", "book#x", "book/", "book/pen"])
async def test_noncanonical_resources_do_not_match(suffix: str) -> None:
    access = _Access(_descriptors(uuid4()))
    template, = await access.reads.list_resource_templates()
    uri = template.uri_template.replace("{item}", suffix)
    assert await access.reads.get_resource_template(uri) is None
    with pytest.raises(ResourceError):
        await template.create_resource(uri, {"item": suffix})
    assert not access.checked


@pytest.mark.parametrize("params", [{"item": "pen"}, {"item": "book", "extra": "pen"}, {}])
async def test_substitutions_must_match_exactly(params: dict[str, str]) -> None:
    access = _Access(_descriptors(uuid4()))
    template, = await access.reads.list_resource_templates()
    with pytest.raises(ResourceError):
        await template.create_resource(template.uri_template.replace("{item}", "book"), params)
    assert not access.checked


async def test_duplicate_route_is_rejected_before_visibility_filtering() -> None:
    first = _descriptors(uuid4())
    with pytest.raises(ValueError, match="Ambiguous managed prompt"):
        _Access((*first, first[0]))
    with pytest.raises(ValueError, match="Ambiguous"):
        _Access((*first, first[2]))


@pytest.mark.parametrize("external_first", [True, False])
async def test_reserved_claims_cannot_win_or_fall_through_to_another_provider(external_first: bool) -> None:
    connector = uuid4()
    access = _Access(_descriptors(connector))
    server = FastMCP()
    owner = ManagedSdkProvider(
        access, access, access, response_factory=ToolResponseMetadataFactory("test", "test"),
        routing=ProviderRouting(server, {}, connector_mode="direct"), max_file_bytes=1024,
    )
    await owner.reconcile()
    fixed, = await owner.list_resources()
    prompt, = await owner.list_prompts()
    external = FastMCP()
    uri = str(fixed.uri)

    @external.prompt(name=prompt.name)
    def prompt_collision() -> str:
        pytest.fail("External reserved prompt dispatched")

    @external.resource(uri)
    def collision() -> str:
        pytest.fail("External reserved handler dispatched")

    @external.resource("ui://umbod-managed/example/index.html")
    def app_collision() -> str:
        pytest.fail("External app dispatched")

    @external.resource("other://example/safe")
    def ordinary() -> str:
        return "ok"

    external.add_template(ResourceTemplate(name="broad", uri_template="{+uri}", parameters={}))
    external.add_template(ResourceTemplate(name="shadow", uri_template="umbod-managed://{+path}", parameters={}))
    external.add_template(ResourceTemplate(name="upload", uri_template="ui://{+path}", parameters={}))
    other = external.providers[0]
    for provider in ((other, owner) if external_first else (owner, other)):
        server.add_provider(provider)
    reserve_managed_reads(server, owner)
    assert len(await server.list_resource_templates()) == 1
    assert len(await server.list_prompts()) == 1
    assert (await server.render_prompt(prompt.name)).messages[0].content.text == "hello"
    assert len(await server.list_resources()) == 2
    assert (await server.read_resource(uri)).contents[0].content == "hello"
    assert (await server.read_resource("other://example/safe")).contents[0].content == "ok"
    concrete = f"umbod-managed://{connector}/catalog+v1/Inventory/details/book"
    assert (await server.read_resource(concrete)).contents[0].content == "hello"
    calls = len(access.calls)
    for forged in (
        concrete.replace(str(connector), connector.hex), concrete.replace("Inventory", "inventory"),
        concrete.replace("umbod-managed", "UMBOD-MANAGED"), concrete.replace("book", "../book"),
        concrete.replace("book", "%62ook"), concrete + "?key=value", concrete + "#fragment",
    ):
        with pytest.raises(NotFoundError):
            await server.read_resource(forged)
    assert len(access.calls) == calls
    access.grants.clear()
    assert not await server.list_prompts()
    assert not await server.list_resource_templates()
    assert await server.get_prompt(prompt.name) is None
    with pytest.raises(NotFoundError):
        await server.read_resource(uri)
    with pytest.raises(NotFoundError):
        await server.read_resource(concrete)
    with pytest.raises(NotFoundError):
        await server.read_resource(uri + "/missing")
    with pytest.raises(NotFoundError):
        await server.read_resource("ui://umbod-managed/example/index.html")
