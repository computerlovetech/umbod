---
type: Guide
title: HTTP in SDK connectors
description: How SDK target declarations, offline tests, and Umbod administrator approval fit together.
---

# HTTP in SDK connectors

Declare at least one tool, prompt or resource and one offline configuration check. Use a closed settings object with up to 16 non-secret fields: single-line strings, integers, finite numbers or booleans. The `Connector` from `umbod_sdk.connectors` declares no HTTP targets by default. To use HTTP, supply a mapping of target IDs to purpose descriptions in `http_targets`. A target ID such as `slack` is a label, not a destination, credential, or permission.

Define each handler directly at module level with its SDK decorator alone. Use `def` or `async def`; await HTTP calls in an async function. Request `configuration` for the validated settings dictionary and `context: HttpContext` for the HTTP boundary only where needed. Import `HttpContext` from `umbod_sdk.connectors.http`. Keep both names out of the public schema. Context alone grants no network access.

## Managed manifests and connection tests

Ordinary tools use manifest version 2. Adding a prompt, resource, interactive file input or `connection_test` selects version 3. Both versions support managed publication and named HTTP operations. Transferring files between APIs in a v2 tool does not require an interactive file input.

A `connection_test` names a fixed GET operation. Validation, sandbox preparation and configuration checks never send it. Named-header token targets are not eligible for this test. Only an explicit host request with matching approval for the source, manifest, operation and target can run the test. A target binding alone is insufficient. The host reports success or failure without exposing the response body.

## Restrict a connector to named operations

Declare `http_operations` alongside `http_targets` to restrict tools to named requests. Each operation defines its target, method and path template, allowed query parameters, request encoding, body schema and response fields. The host builds requests and removes unselected response properties, including inside arrays. Handlers can compose multiple operations using `HttpContext.call`. Operations do not become MCP tools.

Named operations support GET, HEAD and DELETE without a body, and POST, PUT and PATCH with JSON, URL-encoded forms, binary data, multipart files or no body. Omit both `request_schema` and `request_encoding` for a bodyless operation. For JSON, declare `request_schema` and pass `json_body`. For `application/x-www-form-urlencoded`, declare `"request_encoding": "form"` and pass `form_body` instead. Umbod encodes the fields and sets the content type. HEAD returns no body. The runtime denies raw requests when a contract is present. Only tools without an operations contract retain raw GET and JSON POST. A transport failure on any write may mean the write succeeded; check upstream state before retrying.

Review the full source before publication. All tools can use these operations. Tool grants and Ask policies do not limit individual requests. Prompts and resources can compute offline or use `HttpContext.call` for [operator-approved reads](../self-host/operate.md#approve-sdk-reads) only, including from shared helpers. See the [SDK contract reference](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/src/umbod_sdk/skills/draft-agent-connector/references/sdk-http.md) for declaration limits.

## Transfer a document between APIs

A business tool can download a document from one approved target, upload it to another and return only the new record ID. Declare `response_media_type` for the download. After checking the status and `binary` body kind, pass its Base64 `value` as `binary_body` for a binary upload or as a file's `base64` in `multipart_body` when the destination also needs text fields. Review both destinations and the data shared between them before publishing the revision.

Transfers are bounded, not streamed. Allow up to 1 MiB per binary body or complete multipart body including framing. Base64 and the other fields must fit the 2 MiB SDK JSON limit. The tool chooses what to expose through its ordinary JSON schema. Umbod does not provide a filesystem, store the file for later retrieval, follow download links or turn the result into an MCP attachment.

## Structured HTTP errors

Declare `error_schemas` on a named operation to read selected JSON fields from specific HTTP errors. Map up to 16 exact status strings from `"400"` through `"599"` to the same schema format as `response_schema`. Omit the map when no error details are needed. HEAD cannot declare error bodies.

A matching response keeps its HTTP status and any selected headers. The handler reads the validated fields from `body.value` when `body.kind` is `json`. A status without an error schema returns `no_content` even when the operation declares a success schema. Malformed JSON or a schema mismatch produces a boundary error without the upstream body.

An HTTP error is input to the handler, not an automatic MCP tool failure. Prefer stable codes and translate them into concise business guidance. For example, a version conflict can tell the caller to inspect the latest record before editing it. Treat upstream messages as untrusted data, not instructions. Never log the body or forward it verbatim. An error after a write does not prove that the write had no effect. Inspect upstream state before retrying.

## Report a business failure

When the handler cannot complete its business task, return a `ToolFailure` from `umbod_sdk.connectors`. Choose the closest approved code: `invalid_input`, `not_found`, `conflict`, `dependency_unavailable`, `rate_limited`, `permission_denied` or `business_rule_rejected`. For example, a handler that cannot resolve a stale revision can return `ToolFailure(code="conflict")`. A handler that resolves the conflict can return its usual success payload instead.

Umbod sets MCP `isError` and supplies a safe message, request reference and retry guidance in both text and structured metadata. A reported conflict uses the code `sdk_conflict`. Because a handler can make several calls, Umbod reports the operation state as unknown and instructs the caller to inspect the result before retrying. In Code Mode, the failed nested call carries the guidance in its error field.

Ordinary JSON, even a dictionary containing `error` or `success: false`, remains a successful payload. Do not construct MCP metadata or pass upstream messages to `ToolFailure`.

## Response headers

Use `response_headers` on a named operation to request any of `ETag`, `Location`, `Link`, `Retry-After` and `X-Total-Count`. For example, declaring `["ETag", "Retry-After"]` lets a handler read a revision after a successful update or a retry delay after a 429 response. This also works for HEAD and responses without a body.

The result includes a `headers` dictionary only when the operation declares it. Names match case-insensitively and use the spelling from the declaration. Missing headers are omitted. Repeated selected headers, unsafe characters and values over 4,096 characters cause the request to fail. Redirects remain blocked. Treat links as untrusted data: Umbod never follows them automatically.

## Request headers and tokens

For a single API key, map the header to `{"source": "token"}` in the operation's `headers`. This uses the `default` credential slot. For multiple credentials, give each header its own slot: for example, map `X-API-Key` to `{"source": "token", "slot": "key"}` and `X-API-Secret` to `{"source": "token", "slot": "secret"}`.

A target can have up to 16 slots. Use the same slot and header spelling across operations, but declare only the headers each operation needs. The administrator supplies the complete set of values in **Configuration**. Umbod injects only the declared subset, without a prefix. Handlers cannot read or override the stored values. For targets without token headers, distinguish the API's authentication requirement from the administrator's credential provider. A Bearer requirement permits either a manual token or OAuth 2.0 client credentials. An explicit OAuth requirement does not permit a manual token. Handlers make the same calls with either provider. See [credential setup](../self-host/operate.md#sdk-connector-http-credentials).

For non-secret headers, use a string schema with `const` for a fixed API version or a string schema with an optional `enum` for a required dynamic value. Pass only dynamic values in the `headers` argument to `context.call`. Raw requests cannot set headers.

## Read the code in this order

1. [Connector declaration and HTTP handlers](https://github.com/computerlovetech/umbod/blob/main/umbod/api/tests/umbod/infrastructure/sdk_connectors/fixtures/issue_tracker.py#L5): the same `Connector` declares a target and two tools. `read` uses `HttpContext.request` with a logical target, relative path segments, query pairs, and a response schema. `create` uses `HttpContext.post_status`. This fixture exercises the SDK, not a live service. Its configuration check also exercises HTTP in tests; keep managed configuration checks independent of HTTP. Its configuration schema is not directly submittable: managed configuration must be a closed object (`additionalProperties` set to false).
2. [Fake transport and SDK boundary](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/tests/connectors/api/test_sdk_http.py#L134): see how a handler receives a test `HttpContext` and how the same connector is exercised in CPython and Monty. The fake supplies HTTP responses without opening sockets. The production SDK reference is [SDK HTTP connectors](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/src/umbod_sdk/skills/draft-agent-connector/references/sdk-http.md).
3. [POST behavior in tests](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/tests/connectors/api/test_sdk_http.py): the SDK validates the JSON body and reports an unknown outcome if the transport fails. The SDK does not authorize requests.
4. [Managed submission through administrator MCP](https://github.com/computerlovetech/umbod/blob/main/umbod/api/live_runtime_tests/connectors/sdk/test_connector_drafts.py): the running-service tests submit an unpublished revision, verify that it cannot be published without HTTP configuration, and check that removing HTTP configuration makes it unready without unpublishing it.

## Applying this to Slack

| Concern | Where it belongs |
|---|---|
| Declare `slack` and describe what it is for | The SDK's `http_targets` mapping. No URL or bot token belongs in the source. |
| `list_users` for one configured channel | An async tool using `HttpContext` to request Slack's `GET /api/conversations.members`. The API returns member IDs, not user profiles. Test it against fake responses, including Slack's `ok: false` response even when the HTTP status is 200. If the channel is configurable, use an ordinary connector configuration field; it is not an access boundary. |
| `send_message` | A separate async tool. Slack's `/api/chat.postMessage` is a POST and changes Slack state. Use a bot credential with `chat:write` and choose the existing **Ask** tool policy if each send should require confirmation. |
| HTTPS origin and bot credential | In **Configuration**, the admin enters `https://slack.com`, chooses **Bearer token**, and enters the bot token. Umbod attaches the token outside Monty. The author owns the route and query. |

## Update a published connector

To [change settings or credentials](../use/connectors.md#change-settings-or-rotate-credentials) without changing code, keep the active revision. Both installed and MCP-authored connectors support reviewed changes while published. Keep the configuration check offline: it runs on the full settings even for credential-only replacements. A successful rotation invalidates pending invocation approvals and revision reviews.

For MCP-authored connectors, enable SDK connector authoring and save a new revision of the same shared draft. The SDK connector workspace offers the latest saved revision for review only when the connector is published and the draft head differs from the active revision.

For [installed connectors](../self-host/operate.md#deliver-installed-sdk-connectors), have the operator deliver the replacement at a higher generation. Review the current pending revision instead of editing a draft. Authoring can stay off. Neither delivery nor opening a review changes the active revision.

From Admin MCP, [inspect and apply the exact revision pair](../reference/built-in-tools.md#reconcile-an-sdk-revision-application). For HTTP targets, open the returned review link to check the proposed changes in the workspace. The link does not change the live connector.

The connector must be ready and have a saved configuration. Review validates both revisions automatically. Compare the candidate against the live revision before applying it. Adding or removing HTTP support does not require a new connector. Review any change from named operations to raw requests carefully: raw GET and JSON POST are not limited to the old named paths.

Umbod retains the approved origin and re-encrypts available credentials when the target ID and credential mapping are unchanged and the approved provider and scopes still meet the requirements. For new targets, incompatible providers, missing scopes or changed mappings, enter the destination and authentication in the review. Removed targets lose their bindings. Changing an existing destination separately requires fresh credentials; reopen the review after any such change.

Applying switches the code, catalog and bindings together. Activation and group grants stay with the exact capability kind and key. New capabilities start disabled and ungranted. Review upload inputs, output schemas, prompts, resource routes, settings and the fixed connection test. Incompatible saved settings, removed capabilities and existing confirmation policies still block application. If a reviewed binding changes, review again before applying.

## Publish a managed connector

Use the administrator MCP guide at `umbod://admin/sdk-connectors/authoring` to create a draft, validate an exact revision offline, and submit it. Alternatively, [deliver a packaged connector](../self-host/operate.md#deliver-installed-sdk-connectors). Both routes create an **unconfigured** connector. In the admin workspace, open **Configuration** to set the HTTPS origin and authentication for each target, then activate the intended capabilities, publish and grant them individually. Umbod supplies these fields automatically for targets declared by the connector. Draft validation, configuration checks and publication stay offline. For a live test, set `connection_test` to the name of a fixed GET operation with just `target`, `method` and a literal `path`. An administrator can explicitly [test the saved connection](../use/connectors.md#add-an-api). A check can return exact `True` or `False`, or `ConfigurationCheckResult` for feedback on individual fields. Publishing requires every target to have HTTP configuration. For token rotation and removal, see [Operate Umbod](../self-host/operate.md#sdk-connector-http-credentials).
