---
type: Guide
title: HTTP in portable connectors
description: How SDK target declarations, offline tests, and Umbod administrator approval fit together.
---

# HTTP in portable connectors

Portable connectors use manifest version 2 only. The `Connector` from `umbod_sdk.connectors` declares no HTTP targets by default. To use HTTP, supply a mapping of target IDs to purpose descriptions in `http_targets`. A target ID such as `slack` is a label, not a destination, credential, or permission.

Define every tool and the configuration check with `async def` at module level. Use the SDK decorator alone on each handler. Even offline, both receive the injected keyword arguments `configuration` and `context: HttpContext`. Import `HttpContext` from `umbod_sdk.connectors.http`. Keep both arguments out of the public tool input schema. Receiving a context does not grant network access. For older connectors, update the source and validate a new revision. Umbod does not rewrite saved source.

## Read the code in this order

1. [Connector declaration and HTTP handlers](https://github.com/computerlovetech/umbod/blob/main/umbod/api/tests/umbod/infrastructure/portable_connectors/fixtures/issue_tracker.py#L5): the same `Connector` declares a target and two tools. `read` uses `HttpContext.request` with a logical target, relative path segments, query pairs, and a response schema. `create` uses `HttpContext.post_status`. This fixture exercises the SDK, not a live service. Its configuration check also exercises HTTP in tests; keep managed configuration checks independent of HTTP. Its configuration schema is not directly submittable: managed configuration must be a closed object (`additionalProperties` set to false).
2. [Fake transport and SDK boundary](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/tests/connectors/api/test_portable_http.py#L134): see how a handler receives a test `HttpContext` and how the same connector is exercised in CPython and Monty. The fake supplies HTTP responses without opening sockets. The production SDK reference is [Portable HTTP connectors](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/src/umbod_sdk/skills/draft-agent-connector/references/portable-http.md).
3. [POST behavior in tests](https://github.com/computerlovetech/umbod/blob/main/packages/umbod-sdk/tests/connectors/api/test_portable_http.py): the SDK validates the JSON body and reports an unknown outcome if the transport fails. The SDK does not authorize requests.
4. [Managed submission through administrator MCP](https://github.com/computerlovetech/umbod/blob/main/umbod/api/live_runtime_tests/connectors/portable/test_connector_drafts.py): the running-service tests submit an inactive revision, verify that it cannot be published without HTTP configuration, and check that removing HTTP configuration makes it unready without unpublishing it.

## Applying this to Slack

| Concern | Where it belongs |
|---|---|
| Declare `slack` and describe what it is for | The SDK's `http_targets` mapping. No URL or bot token belongs in the source. |
| `list_users` for one configured channel | An async tool using `HttpContext` to request Slack's `GET /api/conversations.members`. The API returns member IDs, not user profiles. Test it against fake responses, including Slack's `ok: false` response even when the HTTP status is 200. If the channel is configurable, use an ordinary connector configuration field; it is not an access boundary. |
| `send_message` | A separate async tool. Slack's `/api/chat.postMessage` is a POST and changes Slack state. Use a bot credential with `chat:write` and choose the existing **Ask** tool policy if each send should require confirmation. |
| HTTPS origin and bot credential | In **Configuration**, the admin enters `https://slack.com`, chooses **Bearer token**, and enters the bot token. Umbod attaches the token outside Monty. The author owns the route and query. |

## What Umbod supports today

Use the administrator MCP guide at `umbod://admin/portable-connectors/authoring` to create a draft, validate an exact revision offline, and submit it. Submission creates an **inactive** connector. In the admin workspace, open **Configuration** to set the HTTPS origin and authentication for each target, then publish and grant access to the intended tools. Umbod supplies these fields automatically for targets declared by the connector. Only admitted public MCP calls can make live GET and JSON POST requests; draft validation and configuration checks remain offline. The connector's configuration check returns `ConfigurationCheckResult`: invalid results can identify individual configuration fields for correction in the setup wizard. Publishing requires every target to have HTTP configuration. For token rotation and removal, see [Operate Umbod](../self-host/operate.md#portable-connector-http-credentials).
