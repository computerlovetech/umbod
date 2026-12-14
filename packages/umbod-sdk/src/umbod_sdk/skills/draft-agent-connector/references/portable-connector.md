# Portable single-file connectors

Use this format for connector source that can be exercised offline in CPython and is intended to be portable to Monty. The dedicated administrator MCP can validate a draft offline and submit a compatible source revision as an inactive managed connector. Configuration checks stay offline. Submitting a version 2 revision does not grant HTTP access. Live HTTP operations require an administrator-bound origin and normal tool publication and permissions; there are no separate HTTP method permissions. For an installed Pydantic plugin, use the [trusted plugin reference](trusted-plugin.md) instead.

## Declare the connector

- Import `Connector` from `umbod_sdk.connectors` and create a module-level connector. Supply `id`, `name`, `description`, `capability_description`, and `configuration`. Set `configuration` to a JSON Schema dictionary, not a Pydantic model. Declare only settings the handlers need.
- Register one `@connector.configuration_check` and at least one `@connector.tool`. Give each tool a unique explicit `name`, a `description`, and an `input_schema` dictionary. Put public argument names, types, descriptions, and required fields in that schema. Use `output_schema` when declaring a contract for the tool's own result.
- Define the configuration check and every tool with `async def` at module level. Use only `@connector.configuration_check` or `@connector.tool(...)` on each handler; draft validation rejects additional decorators. Accept both injected keyword arguments, `configuration` and `context: HttpContext`, even when unused or entirely offline. Import `HttpContext` from `umbod_sdk.connectors.http`. Keep both arguments out of the public tool input schema.
- Export the contract using `connector.manifest()`, not `registration()`. Only manifest version 2 is supported. Omit `http_targets` by default; this declares no targets. If a tool needs HTTP, declare its targets as described in the [portable HTTP reference](portable-http.md). Portable manifests do not include prompts, resources, icons, or extensions.

## Return a configuration check result

Import `ConfigurationCheckResult` from `umbod_sdk.connectors`. Return `ConfigurationCheckResult.valid()` on success and `ConfigurationCheckResult.invalid(message=..., field_messages=...)` on failure. Either detail may be omitted. Map configuration field names to feedback in `field_messages`, and keep all messages free of credentials and other sensitive values. Do not return booleans, dictionaries, or custom result types. Use the factories and result fields in portable source, not Pydantic-specific methods.

## Verify offline

Check that `manifest()` succeeds, is JSON-serializable, and describes the expected tools and schemas. Await the decorated handlers directly with controlled inputs, `configuration`, and `context`. For offline handlers, pass an `HttpContext` with an async `dispatch` callback that fails the test on any request. Verify the configuration result's `valid` flag and any failure feedback. Manifest export does not validate individual invocations. Keep the connector independent of Umbod application internals and installed-plugin dependencies. Never use live credentials in a test.
