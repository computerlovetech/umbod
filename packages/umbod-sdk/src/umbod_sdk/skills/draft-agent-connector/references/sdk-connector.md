# SDK connectors

Use one SDK contract for an administrator MCP draft or a package delivered as read-only data. Both run the verified active revision in Monty. Identical files give the same digest and declarations, not the same deployment, credentials or grants. Use Python 3.14 and `umbod-sdk` for trusted local tests. See the [complete examples](sdk-examples.md).

## Organize the source

Keep the connector and all decorated handlers in a nonblank `connector.py`. Add up to 15 extras including helpers, text assets and an optional icon. All contents together must fit in 65,536 UTF-8 bytes, without NUL characters.

- For helpers and text assets use flat filenames of at most 64 ASCII characters matching `[A-Za-z][A-Za-z0-9_]*\.(py|txt|json)`. Names must be unique ignoring case. Avoid Windows device names.
- The only SVG allowed is `icon.svg`. It counts as an extra and toward the aggregate limit. Keep it within 16 KiB, 128 elements and depth eight. Use a namespaced SVG root with a positive-size `viewBox`, simple static shapes, groups and paths, and literal colors or `none`. Avoid styles, events, links, scripts, animation, XML declarations, entities and external content. Only the approved active icon appears in the workspace; omit it for initials.
- Import Python helpers by stem using absolute imports. No nested packages. Helper names must not shadow keywords, builtins, standard library modules, `connector`, `umbod`, `umbod_*`, SDK, Monty or host bindings, regardless of case.
- Monty exposes only the extras under read-only `/bundle/`. Read assets with `pathlib.Path.read_text` using their absolute sandbox paths. Both `.txt` and `.json` are plain text; parse JSON yourself. No binary assets or host files.

For MCP, send the entry text as `source` and all extras as a `files` mapping from filename to text. Omitting `files` on save removes the previous extras.

## Declare a managed connector

- Import `Connector` from `umbod_sdk.connectors` and bind a module-level instance named `connector`. Supply `id`, `name`, `description`, `capability_description`, and `configuration`. Set `configuration` to a JSON Schema dictionary, not a Pydantic model. Declare only settings the handlers need.
- Register one `@connector.configuration_check` and at least one tool, prompt or resource. Define each handler directly at module level with its single SDK decorator and a distinct, stable function binding. Do not reassign handlers or register them dynamically, twice, through aliases or in helpers.
- Use `def` or `async def`. The host calls once and awaits a returned coroutine once, including one returned by a synchronous function. It never retries a signature error. Request only the hidden keywords you need: `configuration` for the validated settings dictionary and `context` for `HttpContext` from `umbod_sdk.connectors.http`. Neither is a public argument. Checks stay offline even with context.
- Export the contract using `connector.manifest()`. Ordinary tools use v2. A prompt, resource, interactive upload tool or `connection_test` selects v3. Setting types and HTTP declarations alone do not change versions. Omit `http_targets` unless you need [HTTP access](sdk-http.md). Umbod checks the entire revision, including disabled capabilities.

## Managed tool schemas

Use `@connector.tool(description=...)`. The function identifier supplies the tool name unless you give a unique `name`. Choose one input style:

- **Inferred:** Omit `input_schema`. Annotate each public named or keyword-only parameter with `str`, `bool`, `int`, `float`, `list[T]`, homogeneous scalar `Literal`, `Optional[T]` or `T | None`. Supply a nonblank description via `Annotated[T, "description"]` or a `parameters` mapping keyed by public name. The mapping overrides annotation text. No positional-only or variadic arguments, arbitrary unions, evaluated expressions or model imports. The inferred object is closed. Without a Python default a key is required, even if nullable. Only compatible finite scalar literals and `None` are supported defaults.
- **Explicit:** Give an object `input_schema` with public properties and omit `parameters`. Use this for nested objects. Match the signature to the schema. Declared nonidentifier keys can pass through `**kwargs`; this never requests hidden values. Requiredness follows `required`, independently of nullability. On omission Python defaults survive; an optional nullable named parameter without a default receives `None`. Supplied null, false, zero and blank strings are not omissions. Do not expect coercion or automatic JSON Schema default insertion.

Declare `output_schema` for the **raw** result if needed; return annotations do not infer it. For inputs and outputs use structural types, properties, required fields, additional-property rules, items, scalar constants or enums, length, count and numeric bounds. No regex, remote resolution, dialect changes or general composition. Limit schemas to 128 nodes, depth eight (root zero), 32 properties or required names per object and 32 entries per enum.

Only ordinary tool inputs support a bounded graph (64 KiB UTF-8). Define up to 32 simple names in root `$defs`. Below properties or items use exact local `$ref` values such as `#/$defs/Task` without sibling assertions. Recursion must descend into child values. Avoid aliases, cycles at the same value and dangling references, even in unused definitions. For nullability use a type paired with null, or `anyOf` with one local reference and a null branch. Reserved host names are excluded at the public boundary, not inside nested business data. Keep inputs within 2 MiB, depth 32, 65,536 values including containers and 262,144 validation work units. Excessive work can reject an otherwise small payload before approval.

## Managed configuration

Use a flat schema with `type: object`, `properties` and `additionalProperties: false`. Use empty properties if no settings are needed. Declare up to 16 non-secret fields with optional `title` and type-matched `enum`. Use `minLength` and `maxLength` for single-line strings and `minimum` and `maximum` for integers or finite numbers. Keep booleans distinct from numbers. List mandatory fields in `required`. Do not rely on defaults or type conversion. Keep authentication separate. Umbod checks the full settings offline even when a published connector only rotates credentials.

## Declare additional capabilities

Names must be unique within each kind. Activation and grants use the exact kind and declared tool or prompt name, fixed URI or template. New capabilities start disabled and ungranted.

- **Prompts:** Supply `name`, `description` and `input_schema` to `@connector.prompt`. Use a closed object with string properties named for keyword arguments. For prompts and resources, string fields may include `title`, `description`, `minLength`, `maxLength`, string `enum` and string `const`. Do not use patterns, references or nested schemas. Optional arguments must be omissible. Return text.
- **Resources:** Pass a URI template first to `@connector.resource`, then the same keywords as for prompts. Use a fixed URI with no inputs or unique whole-segment placeholders matching all required properties, with no optional properties. Avoid overlapping routes, traversal, escapes, queries and fragments. The host extracts arguments from the URI without fetching it. Return JSON, including text. Neither prompts nor resources accept `ToolFailure`.
- **Interactive files:** Set `upload` on `@connector.tool` to the name of one required file parameter. Omit `parameters` and `input_schema`. The host supplies a validated file separately from JSON arguments through the upload path only. Use `filename`, `media_type`, `size` and `read()`; never log the contents. An MCP App collects the file after the public tool opens the picker. Every tool on this connector requires Direct exposure, even when the upload is disabled. Ask can still require approval.
- **Connection tests:** Set `connection_test` on `Connector` to a [fixed GET operation](sdk-http.md). This is not a handler or part of the offline configuration check.

## Return a tool result

Return a JSON value matching the optional `output_schema`. The tool result is separate from any HTTP response schema. For business failures, use [ToolFailure and recovery](sdk-errors.md).

## Return a configuration check result

Import `ConfigurationCheckResult` from `umbod_sdk.connectors`. Return `ConfigurationCheckResult.valid()` on success and `ConfigurationCheckResult.invalid(message=..., field_messages=...)` on failure. Either detail may be omitted. Map configuration field names to feedback in `field_messages`, and keep all messages free of credentials and other sensitive values. For a simple check, exact `True` means success and `False` means generic rejection. Integers, dictionaries and custom results are invalid. Use the factories and result fields in SDK source, not Pydantic-specific methods.

## Verify offline

Follow the [offline testing checklist](sdk-testing.md) before submitting a draft.
