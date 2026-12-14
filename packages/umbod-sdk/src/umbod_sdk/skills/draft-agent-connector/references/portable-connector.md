# Portable single-file connectors

Use this format for connector source that can be exercised offline in CPython and is intended to be portable to Monty. The administrator MCP can validate a draft offline and submit a compatible source revision as an inactive managed connector. Keep one self-contained Python file without import-time side effects. Install `umbod-sdk` with Python 3.14 or newer for local development. See the [complete examples](portable-examples.md).

## Declare the connector

- Import `Connector` from `umbod_sdk.connectors` and bind a module-level instance named `connector`. Supply `id`, `name`, `description`, `capability_description`, and `configuration`. Set `configuration` to a JSON Schema dictionary, not a Pydantic model. Declare only settings the handlers need.
- Register one `@connector.configuration_check` and at least one `@connector.tool`. Give each tool a unique explicit `name`, a `description`, and an `input_schema` dictionary. Put public argument names, types, descriptions, and required fields in that schema. Use `output_schema` when declaring a contract for the tool's own result.
- Define the configuration check and every tool with `async def` at module level. Use only `@connector.configuration_check` or `@connector.tool(...)` on each handler; draft validation rejects additional decorators. Accept both injected keyword arguments, `configuration` and `context: HttpContext`, even when unused or entirely offline. Import `HttpContext` from `umbod_sdk.connectors.http`. Keep both arguments out of the public tool input schema.
- Export the contract using `connector.manifest()`, not `registration()`. Only manifest version 2 is supported. Omit `http_targets` by default; this declares no targets. If a tool needs HTTP, declare its targets as described in the [portable HTTP reference](portable-http.md). Portable manifests do not include prompts, resources, icons, or extensions.

## Managed tool schemas

SDK validation alone does not establish that a tool can be published. Use an object input schema for the public arguments. For managed inputs and outputs, use `type`, `properties`, `required`, `additionalProperties`, `items`, scalar `const` and scalar `enum` values. Length, item count, property count and numeric bounds are supported. Avoid references, composition (`oneOf`, `anyOf`, `allOf`), `format` and `pattern`.

Each schema allows 128 nodes at most, with the root at depth zero and a maximum depth of eight. Limit each object to 32 properties and 32 required names, and each enum to 32 values. These limits are separate from the [HTTP contract rules](portable-http.md).

## Managed configuration

Use a flat schema with `type: object`, `properties` and `additionalProperties: false`. Use empty properties if no settings are needed. Otherwise declare at most 16 non-secret string fields with optional `title`, `minLength`, `maxLength` and `enum`. List mandatory fields in `required`. Do not define authentication fields. Check settings offline without making HTTP calls.

## Return a tool result

Return a JSON value matching the optional `output_schema`. The tool result is separate from any HTTP response schema. For business failures, use [ToolFailure and recovery](portable-errors.md).

## Return a configuration check result

Import `ConfigurationCheckResult` from `umbod_sdk.connectors`. Return `ConfigurationCheckResult.valid()` on success and `ConfigurationCheckResult.invalid(message=..., field_messages=...)` on failure. Either detail may be omitted. Map configuration field names to feedback in `field_messages`, and keep all messages free of credentials and other sensitive values. Do not return booleans, dictionaries, or custom result types. Use the factories and result fields in portable source, not Pydantic-specific methods.

## Verify offline

Follow the [offline testing checklist](portable-testing.md) before submitting a draft.
