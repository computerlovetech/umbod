# Portable single-file connectors

Use this format for connector source that can be exercised offline in CPython and is intended to be portable to Monty. The dedicated administrator MCP can validate a draft offline and submit a compatible source revision as an inactive managed connector. Configuration checks stay offline. Submitting a version 2 revision does not grant HTTP access. Live GET and POST require an administrator-bound origin and normal tool publication and permissions; there are no separate HTTP method permissions. For an installed Pydantic plugin, use the [trusted plugin reference](trusted-plugin.md) instead.

## Declare the connector

- Import `Connector` from `umbod_sdk.connectors` and create a module-level connector. Supply `id`, `name`, `description`, `capability_description`, and `configuration`. Set `configuration` to a JSON Schema dictionary, not a Pydantic model. Declare only settings the handlers need.
- Register one `@connector.configuration_check` and at least one `@connector.tool`. Give each tool a unique explicit `name`, a `description`, and an `input_schema` dictionary. Put public argument names, types, descriptions, and required fields in that schema. Use `output_schema` when declaring a contract for the tool's own result.
- Accept `configuration` as an injected keyword wherever the handler needs settings. Do not expose it in the public tool schema. HTTP-enabled connectors also receive an injected `context`; follow the [portable HTTP reference](portable-http.md) for that format.
- Export the contract using `connector.manifest()`, not `registration()`. Manifest version 1 applies without HTTP targets; a nonempty `http_targets` declaration opts into version 2. Portable manifests do not include prompts, resources, icons, or extensions.

## Return a configuration check result

Import `ConfigurationCheckResult` from `umbod_sdk.connectors`. Return `ConfigurationCheckResult.valid()` on success and `ConfigurationCheckResult.invalid(message=..., field_messages=...)` on failure. Either detail may be omitted. Map configuration field names to feedback in `field_messages`, and keep all messages free of credentials and other sensitive values. Do not return booleans, dictionaries, or custom result types. Use the factories and result fields in portable source, not Pydantic-specific methods.

## Verify offline

Check that `manifest()` succeeds, is JSON-serializable, and describes the expected tools and schemas. Call the decorated handlers directly with controlled inputs and configuration to test their behavior; check both the configuration result's `valid` flag and any failure feedback. Manifest export does not validate individual invocations. Keep the connector independent of Umbod application internals and installed-plugin dependencies. Never use live credentials in a test.
