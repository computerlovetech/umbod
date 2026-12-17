---
description: Umbod REST endpoints for personal access tokens, group grants, and files, and where to find the full OpenAPI contract.
---

# REST API

The REST API is served under `/api`. The administrator contract is at `/api/admin/openapi.json`, and `/api/me/profile` returns the current identity and what it may do.

In a team deployment, clients that are not browsers send `Authorization: Bearer <access token>` from your identity provider. With [`umbod local serve`](../self-host/local.md), loopback REST requests use the Local mode identity (`local@umbod.invalid`) without an access token. Browser requests that change data must send `X-Umbod-Web-Request: 1`.

## Personal activity

These `GET` routes under `/api/me/activity` return only the authenticated account's data. They do not accept personal access tokens or return raw telemetry.

| Path | Result |
| --- | --- |
| `/harnesses` | Observed harnesses and variants, independent of the selected period |
| `/summary` | Full selection totals and optional `group_by` rankings: harness, variant, agent, provider, model, tool, outcome, operation or day |
| `/operations` | Operations, newest first; use `order=asc` for a timeline |
| `/operations/{id}` | Safe operation detail, usage and related IDs |
| `/conversations` | Matching conversations, optionally searched by `q` |
| `/conversations/{id}` | Summary of one conversation in the selected window |
| `/collection` | Retained receipt counts and processing lag, optionally filtered by `signal` |
| `/mcp/summary` | Independent server request counts, daily activity and top tools |

Except for discovery and operation detail, supply RFC 3339 `from` and `to` timestamps. Windows include `from`, exclude `to` and span at most 90 days. Summary, operation list and conversation reads accept `harness`, `variant` (requires harness), `conversation_id`, `agent`, `provider`, `model` (requires provider), `operation`, `outcome` and `tool`. Use the `filters` returned by a group to drill down. Missing measurements are `null`; check coverage before comparing totals.

For related projection reads, reuse the returned `snapshot` for up to 15 minutes. Lists and grouped summaries accept `limit` (1–100, default 20). Pass `next_cursor` as `cursor` with the same snapshot and selection. On `410`, start again without either token. Collection and MCP reads are live and independent. Invalid selections return `422`, missing or inaccessible details `404`, and unavailable readers `503`.

## Personal access tokens

A personal access token lets a user's agent send [telemetry](../self-host/telemetry.md). It cannot sign in or do anything else. Users also manage tokens in the workspace under **Access tokens**. Choose a duration or **Never** for no expiration. Tokens with no expiration can still be revoked.

| Method | Path | Does |
| --- | --- | --- |
| `POST` | `/api/me/personal-access-tokens` | Create a token |
| `GET` | `/api/me/personal-access-tokens` | List your tokens, without secrets |
| `DELETE` | `/api/me/personal-access-tokens/{token_id}` | Revoke a token. Takes effect immediately |

Create a token with all three fields:

```json
{
  "name": "laptop",
  "expires_at": "2027-01-31T00:00:00Z",
  "permissions": { "telemetry": "write" }
}
```

| Field | Rule |
| --- | --- |
| `name` | 1 to 256 characters |
| `expires_at` | A future time with a timezone, or explicit `null` for no expiration |
| `permissions` | `{"telemetry": "write"}` is the only supported permission |

The response is `201` with `metadata` and the `token`. The token is shown once, so store it right away. Umbod keeps only a hash.

| Status | Meaning |
| --- | --- |
| `422` | Invalid request. Nothing is granted by default |
| `404` | The token does not exist or belongs to someone else |
| `503` | Storage failed. The change was not made |

## Connector tool exposure

Use the existing administrator capability endpoint with `include=exposure`:

`GET /api/admin/connectors/{connector_kind}/{connector_id}/capabilities?include=exposure`

The kind is `native`, `downstream_mcp` or `portable`. The connector ID selects one configured instance. `policy.mode` sets its default, and `policy.groups` maps registered group IDs to overrides for that instance. Each mode must be `direct`, `deferred` or `code_mode`. There is no per-tool mode field.

Read `exposure.revision` before updating. An unconfigured connector starts at revision 0 with Direct mode and no group overrides.

Send `PATCH` to the same URL. This example sets Direct as the default and selects Code Mode for one group. Replace `accounting` with a registered group ID.

```json
{
  "operations": [{
    "operation": "set_tool_exposure",
    "expected_revision": 0,
    "policy": {
      "mode": "direct",
      "groups": {
        "accounting": {"mode": "code_mode"}
      }
    }
  }]
}
```

The operation replaces the whole policy. To reset it, send `{"mode":"direct","groups":{}}` as the policy with the current revision. An unchanged policy keeps its revision. On HTTP 409, review `detail.current` before retrying. Native connectors with file-upload tools require Direct mode for the default and every group.

Changes apply to running workers without a restart and never grant permissions. See [discovery and execution](built-in-tools.md#connector-discovery-and-execution) for how overlapping grants combine.

For built-in providers, request `?include=exposure` on the existing settings URL. Use `GET` to read and the method below to replace exposure. Send the single `set_tool_exposure` operation object directly, without the `operations` array. The response is `{"exposure":{"revision":…,"policy":…}}`. Other settings remain unchanged.

| Provider | Settings URL | Write method |
| --- | --- | --- |
| Filesystem | `/api/admin/system-settings/filesystem` | `PATCH` |
| Agent diagnostics | `/api/admin/agent-behaviour/configuration` | `PUT` |

## Group grants

Use `GET /api/admin/permissions/group-grants?group_id=…` to read stored grants for an exact, registered group. Use the same URL with `PATCH` and send the `Group-Instance` header from that response. On `409 group_instance_changed`, read the group again and review the change before submitting it. A successful PATCH returns `204 No Content`.

For group-specific tool exposure, read `GET /api/admin/permissions/assignable-targets?include=exposure`. Each connector includes its `exposure` policy and revision and a `direct_only` flag. The `patch_connectors` batch accepts an optional `exposures` array of changes with `connector_id`, `expected_revision` and `mode`. Use the exact assignable connector ID. Set `mode` to `direct`, `deferred` or `code_mode`, or use `inherit` to remove this group’s override. Overrides can be saved alone or with grants. A stale revision rejects the entire batch with `409 tool_exposure_revision_conflict`.

To migrate from the old connector permission PUTs, register missing groups through `POST /api/admin/groups`. Send the same `connectors` and `capabilities` lists together with `operation: "patch_connectors"`. The batch saves as one transaction. Read the updated grants with GET instead of expecting a response body from the write.

Skill changes and shared namespace group access require verified administrator sign-in. For one group’s namespace access, use `set_namespace_access` with the current namespace policy revision and `read`, `read_write`, or `none`. To save the whole namespace policy or edit a personal file’s shares, use the routes below.

## Files

Requests act with the current identity’s permissions. IDs are UUIDs: use the ones the API returns.

| Method | Path | Does |
| --- | --- | --- |
| `POST` | `/api/me/filesystem/home` | Return your personal namespace, creating it if needed |
| `GET` | `/api/me/filesystem/namespaces` | List the namespaces you can access |
| `GET` | `/api/me/filesystem/shared-with-me` | List items shared directly with you |
| `PATCH` | `/api/me/filesystem/nodes/{id}` | Rename, move, or change metadata. Send the current revision in `If-Match` |
| `GET` | `/api/me/filesystem/nodes/{id}/access` | List an item's shares. Returns an `ETag` |
| `PUT` | `/api/me/filesystem/nodes/{id}/access` | Replace an item's shares for `recipient_type=group` or `user`. Send the `ETag` in `If-Match` |
| `GET` | `/api/me/filesystem/nodes/{id}/access/recipients` | Search for groups and users to share with (`query`, optional `recipient_type`) |

Administrators manage shared namespaces:

| Method | Path | Does |
| --- | --- | --- |
| `GET`, `POST` | `/api/admin/filesystem/namespaces` | List and create |
| `PUT` | `/api/admin/filesystem/namespaces/{namespace_id}` | Replace the name and group access. Send `expected_revision` |
| `DELETE` | `/api/admin/filesystem/namespaces/{namespace_id}` | Delete an empty namespace |

On `412` or a revision conflict, read the resource again and reapply your change. Add `?delivery=stream` to a content download to receive the bytes from Umbod instead of a redirect to S3.
