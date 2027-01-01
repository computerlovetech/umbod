---
description: Umbod REST endpoints for personal access tokens, permission grants, and files, and where to find the full OpenAPI contract.
---

# REST API

The REST API is served under `/api`. The administrator contract is at `/api/admin/openapi.json`, and `/api/me/profile` returns the current identity and what it may do.

In a team deployment, clients that are not browsers send `Authorization: Bearer <access token>` from your identity provider. With [`umbod local serve`](../self-host/local.md), loopback REST requests use the Local mode identity (`local@umbod.invalid`) without an access token. Browser requests that change data must send `X-Umbod-Web-Request: 1`.

## Collection pages

These `GET` routes return the complete collection unless you request a page:

| Path | Complete list field |
| --- | --- |
| `/api/me/filesystem/nodes/{parent_id}/children` | `nodes` |
| `/api/me/filesystem/shared-with-me` | `nodes` |
| `/api/admin/groups` | `groups` |
| `/api/admin/skill-sources` | `items` |

Send `?page_size=N` for the first page, where `N` is an integer from 1 to 200 without leading zeros. Continue with `?page_size=N&cursor=C` using the previous `page.next_cursor` as `C`. Treat cursors as opaque. Keep the route, identity and page size unchanged. Do not send duplicate or unrelated query parameters.

| Response | `items` | `page.has_more` | `page.next_cursor` |
| --- | --- | --- | --- |
| Nonfinal page | Exactly `N` items in collection order | `true` | Opaque string |
| Final page | Remaining items in collection order | `false` | `null` |
| Empty collection | `[]` | `false` | `null` |

Each request checks access again. A visible change anywhere in the list can invalidate a cursor. Pagination errors return HTTP `422` with `detail.code` set to `validation_error`. Check `detail.issues[0].code` to decide how to recover:

- `invalid_cursor` (path `query.cursor`): discard earlier pages and start again without a cursor.
- `invalid_pagination` (path `query`): correct the query parameters.

Paging limits response size; the server still reads the complete visible collection for each page. Use a single unpaged request when you need the full list.

## Activity

Use the same `GET` paths under `/api/me/activity` for your own activity or `/api/admin/activity` for all users’ activity. The latter requires an administrator and includes the administrator’s own records. Neither scope includes unowned records, accepts personal access tokens or returns raw telemetry. Treat IDs as opaque and reuse IDs, snapshots and cursors only within the same account and scope.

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

## MCP agent administration

Administrator access is required. Paths below are relative to `/api/admin/tokens/agents`. All responses use `Cache-Control: no-store`. Only creation and rotation return a secret, as `{metadata, token}`. Use that bearer only on [public MCP](../self-host/operate.md#mcp-agent-tokens).

| Method | Path | Request and result |
| --- | --- | --- |
| `GET` | Base | List agent metadata without secrets |
| `POST` | Base | Supply `display_name`, `memberships`, `expires_at`; returns 201 |
| `PUT` | `/{agent_id}` | Replace `display_name` and `memberships` with `expected_revision`; returns metadata |
| `POST` | `/{agent_id}/rotate` | Supply `expires_at`; replaces the credential, preserving assignments |
| `DELETE` | `/{agent_id}` | Revoke the current credential (204) |
| `DELETE` | `/{agent_id}/credentials/{credential_id}` | Remove the matching revoked credential from the list (204) |

Metadata contains `agent_id`, `display_name`, `memberships`, `stale_memberships`, `revision`, `credential_id`, `expires_at` and `status`. Use a nonblank name and an explicit array of `{group_id, instance_id}` pairs, one per group ID. Copy both fields from the [group catalogue](#permission-targets). Use `[]` for no groups. Stale pairs remain in memberships and also appear in `stale_memberships`. Expiry must be a future timestamp with a time zone or explicit `null` for no expiry.

## Permission targets

Administrator-only `GET /api/admin/permissions/targets` returns a `targets` array sorted by unique `kind` with `Cache-Control: no-store`. Each entry has `administration` and a list of eligible `domains`, sorted by `domain`. Each domain includes a boolean `requires_opt_in`. The catalogue describes assignment policy, not identities, credentials, edit authority or effective access.

Use `/api/admin/permissions/targets/{kind}/{id}` with one suffix: `/connector-grants`, `/skill-grants`, `/filesystem-grants` or `/tool-exposure`. Supply the canonical 32-character hexadecimal ID. GET returns the registered domain view with `target` containing `kind` and `target_id`. The administration policy determines the only permitted write:

- `group_instance`: [PATCH a group](#group-grants) by immutable registration ID. Success returns `204 No Content`.
- `replacement`: PUT the complete editable state for the domain and receive the refreshed view. A recipient need not be able to sign in.

Use `GET /api/admin/groups` for both agent memberships and permission selection. Complete `groups` and [paged](#collection-pages) `items` contain `group_id` (exact registered name), `label`, `description`, `revision` and `instance_id`. Metadata edits change the revision, not the instance ID. The metadata PUT response omits `instance_id`. Deleting and recreating a name creates a new instance and invalidates earlier catalogue cursors.

The server checks administrator access, target visibility, domain eligibility and write authority. Treat `can_edit` as read-only. Responses, including errors, use `Cache-Control: no-store`. Expect 401 or 403 for denied access, 404 for missing or ineligible targets, 409 for conflicts, 422 for invalid requests, 503 for unavailable storage and a sanitized 500 for unexpected failures.

`connectors` never requires activation. Only `skills`, `filesystem` and `tool_exposure` can require it, and tool exposure requires connector eligibility. When a view reports `requires_opt_in: false`, `enabled` is always true; send true on replacement. Disabling an ungated domain is invalid. Agents require opt-in for all three.

### Assignable connectors and capabilities

`GET /api/admin/permissions/assignable-targets` takes no selector. It returns two arrays:

- `connectors`: `connector_id`, `display_name`, `icon_url`, `direct_only` and `exposure` with `revision` and `default_mode`. The default reflects deployment settings and Direct-only restrictions.
- `capabilities`: `connector_id`, `capability_kind`, `capability_key`, `display_name` and `description` (empty string when unavailable).

Inventory contains no group overrides. Read the selected target’s `/tool-exposure` view for its choices. Use [connector tool exposure](#connector-tool-exposure) for full policy inspection.

### User lookup

When `UMBOD_PERMISSIONS_USER_GRANTS_ENABLED=false`, the target catalogue omits `user`. For otherwise authorized administrators, both lookup endpoints and valid GET and PUT requests for all four user permission domains return 404 with `Cache-Control: no-store`. Existing grants and exposure overrides remain effective. See [user grant administration](https://github.com/computerlovetech/umbod/blob/main/umbod/README.md#user-grant-administration) for defaults and rollout.

When administration is enabled, verified upstream administrators can look up users observed for their exact issuer. Both endpoints use `Cache-Control: no-store`.

- `GET /api/admin/identity-directory/users` searches for a case-insensitive substring in profile fields, never the subject. Omit the query to list observed users. Optional `query` accepts up to 1,000 characters; `limit` defaults to 50 (1–100). The response contains `users` entries with `user_id` and `name`, plus `has_more`. Narrow the query when more matches exist.
- `GET /api/admin/identity-directory/users/{user_id}` returns only `user_id` and `name`, even when the user is outside the current page. Use the 32-character hexadecimal ID as returned. Unknown users return 404. Invalid IDs or search parameters return 422.

Use kind `user` and the returned `user_id`, not a subject or email address. User views show direct assignments only, not group history or the caller’s combined access. Unrestricted, verified sign-ins use direct grants alongside current groups. Selected-group MCP tokens cannot use direct grants. Users need no managed credential or opt-ins. Send `true` for `enabled` and `node_shares_enabled` wherever required.

### User and agent permissions

Verified administrators and the configured simulated administrator authenticated in local development can edit all four agent permission categories. Local semantic JWT administrators can edit connector grants only. For skills, shared namespaces and tool exposure, use the server’s response-only `can_edit` flag to determine whether editing is available. The server checks authorization again on every PUT. These rules do not change group permissions.

For connector, skill and shared namespace grants, use `GET` and `PUT` under `/api/admin/permissions/targets/{kind}/{id}`. For agents, use `agent` and the `agent_id`. Both operations return the current view with `Cache-Control: no-store` and the exact `target` pair (`kind`, `target_id`). Direct and inherited assignments appear at the top level for connectors and skills, and on each namespace row for files. Inherited assignments are read-only. Send the complete `direct` array on replacement. An empty array clears only direct grants.

**`/connector-grants`** returns an independent `revision` starting at 0 and inherited entries of `{group_id, instance_id, capabilities}`. Send `expected_revision` and `direct` on PUT. Direct and inherited capabilities use exact `{connector_id, capability_kind, capability_key}` references. Kinds are `tool`, `prompt`, `resource` and `resource_template`. Add only assignable shared capabilities from `GET /api/admin/permissions/assignable-targets`. A previously granted capability that is no longer listed can be retained or removed.

**`/skill-grants`** returns `etag`, `enabled`, `requires_opt_in`, `can_edit`, catalogue `items`, inherited entries of `{group_id, instance_id, skills}` and `effective` access. Skill references use `{source_id, name}` with a hyphenated source UUID. Send `expected_etag`, `enabled` and `direct` together on PUT. Agent Skills start disabled. Assignments can be staged while disabled; `effective` stays empty until enabled, then includes approved direct and inherited skills without duplicates.

**`/filesystem-grants`** returns `target`, `etag`, `enabled`, `node_shares_enabled`, `node_share_control`, `requires_opt_in`, `can_edit` and `namespaces`. `node_share_control` is response-only. When it is false, there is no node-sharing toggle and `node_shares_enabled` must stay true on PUT. Each shared namespace row includes `namespace_id`, `root_node_id`, `name`, `description`, `direct`, `inherited` entries of `{group_id, instance_id, access}`, and `effective`. Direct and effective levels are `none`, `read` or `read_write`. On PUT send `expected_etag`, both booleans (`enabled`, `node_shares_enabled`) and the complete `direct` array of `{namespace_id, access}`. Use lowercase hyphenated UUIDs and only `read` or `read_write`; omit unassigned namespaces. Effective access is the strongest configured grant when enabled and `none` otherwise. It does not indicate token validity or whether the instance allows MCP file access.

For agents, `node_shares_enabled` defaults to false. It controls direct file and folder shares and shares with current groups, including existing group Delete and Share. You can stage it while `enabled` is false. Both switches and the namespace assignments are saved together. Neither switch changes the shares themselves. Namespace `read_write` includes Delete but not Share. Namespace rows exclude ownership and item shares. Turning off item shares affects neither ownership nor namespace rights. [Upgrading to v2](../self-host/operate.md#upgrade-filesystem-access) requires fresh opt-ins.

Use the revision or etag from the latest read. On 409, reload before editing again and repair stale memberships first. Missing or ineligible targets return 404, invalid requests or grants return 422 and unavailable storage returns 503.

### User and agent tool exposure

Use `GET` and `PUT /api/admin/permissions/targets/{kind}/{id}/tool-exposure`. Administrators can read the view and replace it when `can_edit` is true. Both responses use `Cache-Control: no-store`. This is separate from [group exposure](#group-grants) and does not change grants.

The view contains `target`, `etag`, `enabled`, `requires_opt_in`, `can_edit`, `overrides` and `providers`. Each provider includes `provider_key`, `display_name`, `available`, `direct_only`, `default_mode` and `operations`. The default is the deployment mode before restrictions. Each operation reports its exact capability key in `operation`, `direct_grant`, contributing `groups` (each with `group_id`, `instance_id`, `mode` and `inherited_default`), saved effective `mode` and `source`.

Resolution order is `enforced_direct`, then an enabled `target` choice, then `groups` if any granting group has an explicit rule, otherwise `default`. Groups without a rule contribute the deployment default; Direct wins over Deferred, then Code Mode. A direct grant adds no vote.

Send only these fields on PUT:

| Field | Value |
| --- | --- |
| `expected_etag` | Latest view's 64-character lowercase hex `etag`. |
| `enabled` | Boolean. Initially false for agents. False stages choices without suppressing group rules or access. |
| `overrides` | Complete array of unique `{provider_key, mode}` entries, including staged choices. Copy each `connector:` key exactly, including any `sdk:` prefix. Mode is `direct`, `deferred` or `code_mode`. |

Omit a provider from the array to inherit; do not send `inherit`. An empty array resets all choices. Only eligible shared connector tools can receive new choices. Unavailable providers with saved choices have no operations. Keep or omit those choices; a previously saved mode incompatible with mandatory Direct can also be retained or cleared, but not newly assigned.

On 409, reload and review the target, grants and provider policies before retrying. Do not retry with a fresh etag alone. A stale or invalid replacement changes neither the switch nor the choices. Missing or unsupported targets return 404, invalid payloads return 422 and unavailable storage returns 503.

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

## System settings

Administrators can discover available namespaces with `GET /api/admin/system-settings`. Each entry in `items` names a `namespace`. Use `GET /api/admin/system-settings/{namespace}` to read its `revision` and `settings`. Each setting reports its `key`, `schema`, effective `value`, `source` and `available_actions`.

| Namespace | Key | Actions | Default |
| --- | --- | --- | --- |
| `filesystem` | `require_mcp_file_deletion_approval` | `set`, `reset` | Deployment policy, otherwise `true` |
| `filesystem-mcp` | `enabled` | `set` | `true`; requires shared persistent storage |
| `sdk-connectors` | `enabled` | `set` | `true` in packaged local mode, otherwise `false` |

Send `PATCH` to the namespace URL with the revision you edited as `expected_revision` and a nonempty `operations` array. Each operation names a distinct `key`. For `operation: set`, include a boolean `value`. For `operation: reset`, omit `value` to remove the override and inherit the deployment or built-in default. Setting a value equal to the default still creates an `admin_override`.

A successful write returns the updated namespace. On `409 revision_conflict`, reload and review the current settings before resubmitting. Changes to other namespaces do not invalidate your revision. The beta `/filesystem/mcp` suffix is now `/filesystem-mcp`; the old single-field request bodies are no longer accepted.

### Provider group mappings

This administrator setting has its own request format. `GET /api/admin/identity-directory/groups` searches values observed for the configured issuer and permission claim, not the provider's full directory. Supply `query` (case-insensitive substring, at most 1,000 characters) and `limit` (1–100, default 50). The response contains `issuer`, `claim`, `groups` with `value`, `first_seen_at` and `last_seen_at`, and `has_more`. Observations are suggestions. Choose registered targets from `GET /api/admin/groups`.

`GET /api/admin/system-settings/provider-group-mappings` returns `source`, ordered `mappings` and `revision`. Each mapping pairs an exact `external_value` with a `group_id`. Case and whitespace matter. Both values must be nonblank. A value can map to multiple groups and vice versa. This controls ordinary access, not administrator membership.

Send `PATCH` to the same URL with the reviewed revision as `expected_revision` and one `operation`:

- `edit`: supply `add`, `remove` or both as arrays with at least one pair in total. Add only missing pairs and remove only existing pairs. Survivors keep their order; additions follow in the supplied order.
- `set`: replace **all** pairs with the supplied `mappings` array. An empty array or removing the last pair keeps an explicit `admin_override`.

Success returns the new snapshot. The revision identifies the source and ordered pairs, not the history of edits. On `409 provider_group_mappings_revision_conflict` or an uncertain result, read again and review before retrying. Invalid batches, including duplicate or overlapping pairs, fail as a whole with `422`. For `unregistered_group`, check the zero-based index in the error location against the indicated array and refresh the group list.

`PATCH` rejects reset (`422`). As a signed-in human administrator, send a same-origin `POST /api/admin/action-reviews` with `X-Umbod-Web-Request: 1`, `operation: reset_provider_group_mappings` and the snapshot’s `expected_revision`. A mismatch returns `409 provider_group_mappings_revision_conflict`. A matching default returns the unchanged snapshot without a review.

For any override, even empty, check the exact ordered pairs and use the [review and decision endpoints](#group-shared-namespace-and-skill-source-deletion) within five minutes. Reset can revoke ordinary access but preserves groups, grants and administrator membership. The completed receipt is the empty `built_in_default` snapshot, not `deleted: true`. Rewriting the override makes approval stale even with identical pairs. On `503 action_review_write_unconfirmed`, read the review by ID; never repeat the decision.

## Shared downstream MCP configuration

For metadata alone, use `PATCH /api/admin/connectors/mcp/{connector_id}`. For connection changes, send one `PUT /api/admin/connectors/downstream_mcp/{connector_id}/configuration`. Include changed metadata in the same request, not in a separate PATCH. For example, on a server that requires no authentication:

```json
{
  "configuration": {"endpoint_url": "https://example.org/mcp", "auth_mode": "none"},
  "metadata": {"display_name": "Accounting"}
}
```

Omit `metadata` for a connection-only change. Otherwise supply a nonempty subset of `display_name`, `capability_description`, `tool_name_prefix` and `public_path`. Do not send `expected_revision` for shared downstream saves. The metadata section is not accepted on SDK configuration reviews or on diagnostics.

Umbod checks the connection and discovers capabilities before saving both sections together. A rejection leaves the previous connector intact. The response describes the saved configuration; reload the connector to read its metadata. A downstream HTTP 503 produces HTTP 422 with `detail.code: unreachable` and `detail.retryable: true`. Retry later. If the save outcome is unknown, reload before submitting again.

### Correct a pending shared update

In the administrator browser, read `GET /api/admin/connector-proposals/{setup_id}`. To change the proposed destination, authentication or credential action, send the current `review_version` and all three public settings to `POST /api/admin/connector-proposals/{setup_id}/reprepare`:

```json
{
  "review_version": 0,
  "endpoint_url": "https://example.org/mcp",
  "authentication": {
    "auth_type": "static_bearer",
    "authorization_mode": "shared",
    "header_type": "bearer",
    "custom_header_name": ""
  },
  "credential_action": "replace"
}
```

Never include a token or metadata in this request. The response is a pending review with the same setup ID and expiry and a new version. It does not test the connection or change the connector. An unchanged proposal needs no correction.

After confirmation, send the reviewed settings, latest `review_version` and all four metadata fields to `POST /api/admin/connector-proposals/{setup_id}/approve`. Supply a fresh `bearer_token` for `replace`; use an empty string for `preserve` or `remove`. On a stale review (HTTP 409) or an uncertain result, read the setup again before taking further action.

## Personal downstream MCP OAuth

Use these administrator routes under `/api/admin/connectors/mcp`. Saving commits the settings **before** checking OAuth. A failed check does not undo the save. Changing OAuth settings unpublishes the connector and requires users to sign in again.

| Method and path | Purpose |
| --- | --- |
| `POST /personal-oauth/discovery` | Preview provider metadata without saving or registering a client. |
| `POST /personal-oauth` | Create an unpublished connector from `metadata` and `configuration` (HTTP 201). |
| `GET /{connector_id}/personal-oauth` | Read the saved overview without contacting the provider. |
| `PUT /{connector_id}/personal-oauth` | Replace `settings` using `policy.revision` as `expected_revision`. |
| `POST /{connector_id}/personal-oauth/check` | Recheck without saving. Send only `expected_revision`, using `setup.revision`. |

For a [proposed policy edit](built-in-tools.md#edit-a-personal-oauth-policy), direct PUT does not complete the review. The authenticated review reads `GET /api/admin/connector-proposals/{setup_id}` and submits the returned `review_version`, `expected_revision` (connector) and `expected_policy_revision` with complete `settings` and `confirm_replacement: true` to `POST /api/admin/connector-proposals/{setup_id}/approve`. Do not send a setup header. After a conflict or uncertain result, read the proposal again without resubmitting.

Except for preview, successful requests normally return `connector`, `policy`, `setup` and `outcome`. The client secret is write-only. Check `connector.publication_status` separately: `ready` means OAuth validated, not that the connector is published or that every publication requirement is met.

- `changes_required`: review `setup.state`. Umbod does not automatically accept a discovered issuer or scopes.
- `required` or `failed`: check the saved settings again. For `in_progress`, wait and read the overview again.
- `unavailable`: OAuth is disabled and `setup` is null. Settings remain editable, but an explicit check returns HTTP 404.

If a save returns `refresh_required` with `connector_id` and `saved_revision`, it **committed**. Read the overview using that ID; do not repeat the write. On HTTP 409 or an uncertain result, reload and review the current state before retrying or publishing.

## SDK connector inventory

Read `GET /api/admin/connectors/inventory` or `GET /api/admin/connectors/inventory/sdk/{connector_id}` with the raw UUID for detail. `unconfigured` means no settings saved yet. `draft` means settings were saved, even an empty object, before first publication. `published` and `unpublished` reflect publication history, not readiness. Check `ready` separately and use `available_actions` for current eligibility (`configure`, `publish`, `unpublish`). `configured` records a saved configuration, not successful connectivity. Only operator deliveries include `installation`. Render the optional `icon_data_url` as an image, not inline SVG. Use initials when absent. Only verified active bytes are eligible, never candidate files.

## SDK connector configuration

Use `GET /api/admin/connectors/sdk/{connector_id}/configuration` to read `published`, settings and declared targets together. The `http_authentication` section includes the active revision, destination metadata and saved binding versions. Credentials are write-only. Every managed workspace save requires a review, even for settings alone. There is no configuration PUT for managed connectors.

Build `changes` from this snapshot:

- Copy the opaque `revision` to `expected_revision` and the UUID `http_authentication.active_revision_id` to `expected_active_revision_id`. They are not interchangeable.
- Omit `configuration` to retain settings. If present, supply the full replacement, including `{}` for an empty schema. Preserve declared JSON scalar types, bounds, choices and the distinction between an omitted optional field and an allowed empty string. Do not stringify numbers or booleans.
- Include `http_targets` with only the edited targets, or `{}` for settings alone. Include `expected_http_versions` for exactly the saved bindings you replace or remove, never for a new binding. A request without settings or target edits is invalid.
- Use `null` to remove a binding permanently. On a published connector, submit removals alone: omit `configuration` even if unchanged and do not add or replace targets. Where permitted, `authentication_type: none` saves a destination without authentication; it does not remove a binding.

For an optional offline settings check, use `POST /api/admin/connectors/sdk/{connector_id}/configuration/validations`. This neither saves nor replaces the check on approval. Reload after HTTP 409 `configuration_changed`.

For an explicit live test, check `connection_test` in the configuration response. An authenticated administrator can send `POST /api/admin/connectors/sdk/{connector_id}/connection-test` with only `expected_revision` copied from `revision`, even before publication. This targets the saved binding, never unsaved edits. The result is `status: success` or `status: failed`, not a response body from the target. Failure need not mean a request was sent. Refresh stale configuration before deciding whether to test again. No test changes readiness or saves settings.

**Workspace save.** Only the initiating human administrator can access the review. Use same-origin JSON requests with `X-Umbod-Web-Request: 1` and no query parameters.

1. Send `POST /api/admin/action-reviews/sdk-bindings` with `operation: save_sdk_bindings`, the raw managed UUID as `connector_id` and the complete `changes` above. Preparation does not save or run the settings check.
2. Check the pending target’s connector, active revision, `removed` and `updated` IDs and `settings` (`unchanged` or `replace`) against the final edits. The review does not return the submitted values. Within five minutes, send `POST /api/admin/action-reviews/{interaction_id}/sdk-bindings` with either `decision: cancel` alone or, after explicit confirmation, `decision: approve` and the identical `connector_id` and `changes`. Editing even one credential requires a fresh review.
3. Only `completed` with the matching target in the receipt and `saved: true` confirms the whole save. Reload the configuration and readiness. For an uncertain response, use only `GET /api/admin/action-reviews/{interaction_id}/sdk-bindings`. Do not resubmit or use the generic decision route.

A reviewed public-settings change can retain an untouched binding only while the reviewed version, target and approved scope still match. Changes to authentication require explicit human confirmation in the GUI, even without secrets. On a published connector, even a credential-only update checks the complete settings offline and requires every target to be locally ready. The previous configuration serves until the entire change commits. An identical settings save that changes nothing preserves the generation; a credential rotation changes it. Before publication you can save settings and targets incrementally. Neither flow tests remote credentials.

Removal interrupts discovery and invocation without changing publication or revoking credentials upstream. A published connector reports `missing_http_authentication` until you restore all missing bindings and correct any other blockers in one reviewed save. Do not republish.

A changed binding at preparation or a mismatched submission returns HTTP 409 (`sdk_binding_changed` or `sdk_review_mismatch`). After a conflict or stale review, reload the snapshot and prepare a new review. Invalid changes return HTTP 422. An unavailable review returns 404. HTTP 503 `action_review_write_unconfirmed` requires inspection by ID, not another save.

**Single removal from Admin MCP.** An authenticated administrator can inspect a handed-off `delete_sdk_target_binding` review with `GET /api/admin/action-reviews/{interaction_id}` and open its `/review` page. Check the connector, HTTP target, active revision and binding version. Send only `decision: approve` or `decision: cancel` to its `/decision` endpoint via same-origin POST with `X-Umbod-Web-Request: 1`. A completed receipt contains the exact `connector`, `target` and `deleted: true`. There is no workspace preparation route for this single-target MCP operation.

SDK browser setup reports `published` on both `waiting_for_user` and `ready`. For first publication after browser approval, `POST /api/admin/connectors/sdk/setup/{setup_id}/publish` checks the saved setup receipt against the connector and active revision. Saving configuration alone does not publish the connector.

## SDK capability activation

Use `GET /api/admin/connectors/sdk/{connector_id}/capabilities` with the raw managed UUID for installed and MCP-authored connectors. The default projection includes tools, prompts, resources (including templates) and description. For a partial projection repeat `include` for the required sections.

Use `PATCH` on the same endpoint with `set_capability_activation` operations. Match the exact `capability_kind` and `capability_key`: a declared name for tools and prompts, the original URI for fixed resources or the original template for resource templates. Do not send public aliases or substituted URIs. Invocation policy applies only to tools. Publication, activation and individual group grants are independent. Exact grants may be staged against current inventory before activation, readiness or publication, never against a pending addition. The combined capability and grant command is [Admin MCP only](built-in-tools.md#desired_stateoperations).

## Connector tool exposure

Use the existing administrator capability endpoint with `include=exposure`:

`GET /api/admin/connectors/{connector_kind}/{connector_id}/capabilities?include=exposure`

The kind is `downstream_mcp` or `sdk`. The connector ID selects one configured instance. `policy.mode` reports the effective default, and `policy.groups` maps registered group IDs to overrides for that instance. Each mode must be `direct`, `deferred` or `code_mode`. There is no per-tool mode field.

Read `exposure.revision` before updating. An unconfigured connector starts at revision 0 with the effective default (normally Direct) and no group overrides.

The capabilities PATCH body accepts only a nonempty `operations` array for activation, tool invocation policy and description changes. Including an exposure operation, alone or mixed with valid operations, rejects the entire request with `422 invalid_capability_request`. [Admin MCP](built-in-tools.md#desired_stateoperations) still supports combined configuration changes.

For REST, use [the selected group’s connector grants](#group-grants). Send `patch_connectors` with `exposures` and the current revision, not the inspected policy or a built-in provider patch. A capability edit and a group patch commit separately. If the patch conflicts, review the latest grants and exposure before editing again.

SDK connectors with file-upload tools require Direct mode for the default and every group. Even an inactive SDK upload sets `direct_only` for the whole connector. Inherited exposure resolves to Direct; incompatible explicit overrides are rejected even without grant changes.

Changes apply to running workers without a restart and never grant permissions. See [discovery and execution](built-in-tools.md#connector-discovery-and-execution) for how overlapping grants combine.

For built-in providers, edit [one group’s override](#group-grants) at a time. There is no system settings HTTP editor for the full built-in policy.

## Skill sources

`GET /api/admin/skill-source-types` returns `items` with a `type`, a `configuration_schema` for the source's `config`, and `supported_operations`. Discovery describes what each provider supports. It does not check repository access or grant permission. GitHub supports `validate`, `create`, `replace`, `delete` and `sync` (status, preview and publication).

`GET /api/admin/skill-sources` lists sources in `items`. Each source has `id`, `name`, `type`, `config` and `configuration_version`. For `github`, `config` contains `repository_url`, `ref`, `directory` and `access`. Use `public` access or reference a configured `github_app` connection by `connection_id`. Credentials belong to the connection, not the source.

Send `name`, `type` and `config` to `POST /api/admin/skill-sources/validate` to check access without saving, or to `POST /api/admin/skill-sources` to create a source. Neither operation publishes skills. Read a source at `/api/admin/skill-sources/{id}`. To replace it, include `expected_configuration_version` in the `PUT` body. To delete it, prepare a [deletion review](#group-shared-namespace-and-skill-source-deletion). On a version conflict (`409`), reload and review the current source before retrying.

For a proposal prepared in Admin MCP, a verified administrator can review `GET /api/admin/skill-source-setups/{setup_id}` in Umbod. A pending review expires after 15 minutes. The GUI sends the final non-secret `source` to `POST /api/admin/skill-source-setups/{setup_id}/approve`, or an empty JSON object to `POST /api/admin/skill-source-setups/{setup_id}/cancel`. Approval saves configuration only. A second approval returns `409 already_saved` without applying its edits. After an uncertain response, read the status before taking further action. A changed source requires fresh review.

Clients should ignore unfamiliar operations and additional response fields. For an unknown source type, show its identity without interpreting its configuration or offering provider-specific actions.

## Group, shared namespace and skill source deletion

Direct DELETE requests for groups, shared namespaces and skill sources are retired. Deletion requires a signed-in human administrator in the workspace. Use the same origin, send `X-Umbod-Web-Request: 1` and do not add query parameters.

1. Send `POST /api/admin/action-reviews` with one of the following requests. Use positive integers for revisions. A pending review does not delete anything.
   - Groups: from `GET /api/admin/groups`, send `operation: delete_group`, the exact `group_id` and `revision` as `expected_revision`.
   - Shared namespaces: from `GET /api/admin/filesystem/namespaces`, send `operation: delete_namespace`, `id` as `namespace_id` (not `root_node_id`), `revision` as `expected_revision` and `root_revision` as `expected_root_revision`.
   - Skill sources: as a verified administrator, send `operation: delete_skill_source`, the saved source’s `id` as `source_id` and `configuration_version` as `expected_configuration_version` (integer from 1 to 9223372036854775807). Do not use the setup ID, candidate ID or publication version.
2. Use `GET /api/admin/action-reviews/{interaction_id}` to check the review. The browser page is at the same path with `/review` appended. Check the operation, target ID, label or name, revisions and consequences before deciding. The review expires after five minutes.
3. On an explicit human decision, send only `decision: approve` or `decision: cancel` to `POST /api/admin/action-reviews/{interaction_id}/decision`. Only `status: completed` with a matching `receipt` containing the corresponding `group_id`, `namespace_id` or `source_id` and `deleted: true` confirms deletion. Otherwise the receipt is null. If the response is lost or uncertain, read the review by ID; do not resubmit.

Group preparation errors use `detail.code`: `404 group_not_found`, `409 group_revision_conflict`, `409 group_mapped`, `409 group_in_use` or `503 group_deletion_check_unavailable`. Invalid requests return `422`. Approval rechecks the registration and its dependencies. A stale, expired or cancelled review cannot be reused.

Namespace preparation returns `404 namespace_not_found` (including personal namespaces), `409` for `namespace_revision_conflict`, `namespace_root_revision_conflict`, `namespace_not_empty` or `namespace_active_uploads`, and `503 namespace_unavailable` in `detail.code`. Approval rechecks the policy, root, contents and uploads. A failed recheck returns `200` with `status: stale`, the code in `rejection` and no receipt.

Skill source preparation returns `404 skill_source_not_found`, `409 skill_source_changed` or `503 skill_source_deletion_unavailable` on failure. Check the name, ID, configuration version, `publication_version` (0 means unpublished), `pending` (candidate UUID or `none`) and `grant_count`. If the source disappears or its configuration, publication, pending preview or exact grants change, approval returns `200` with `status: stale`, a `rejection` code and no receipt. On `503 action_review_write_unconfirmed`, read the review before taking any further action.

## Group grants

Use the [permission target routes](#permission-targets) with kind `group` and the catalogue’s `instance_id`, never the group name, label or metadata revision. Every GET includes `group_id` alongside `target`. Combined assignment inspection and resource filtering are available through [Admin MCP](built-in-tools.md), not these routes.

Group writes require a verified administrator. The local development exception permits eligible administrators to patch connectors only. Built-in changes also require trusted settings access; disabling authentication does not confer it.

**`/connector-grants`** returns whole connector IDs in `connectors` and explicit `{connector_id, capability_kind, capability_key}` references in `direct`. PATCH accepts only `operation: patch_connectors` with at least one change and no duplicate targets within a list:

- `connectors`: `connector_id` and `permission_status` (`enabled` or `disabled`).
- `capabilities`: an exact reference and `permission_status`. Use individual capabilities for managed SDK grants.
- `exposures`: `connector_id`, `expected_revision` and `mode` (`direct`, `deferred`, `code_mode` or `inherit` to clear). Read revisions and Direct-only restrictions from `GET /api/admin/permissions/assignable-targets`.

Changes commit together. Invalid grants or a stale exposure revision (`409 tool_exposure_revision_conflict`) reject the entire batch.

**`/skill-grants`** returns `can_edit` and approved catalogue `items` with `source_id`, `source_label`, `name`, `description` and `granted` (explicit assignment, not effective access). PATCH one `operation` (`grant` or `revoke`) with `action: use` and a `resource` containing `kind: skill`, `source_id` and `name`. Refresh the catalogue if publication changed.

**`/filesystem-grants`** returns `can_edit`, `namespaces` and read-only `nodes` assignments. Each node assignment contains `action` and a `resource` with `kind: filesystem_node`, `node_id`, `issuer` and `scope`. Namespace rows contain `namespace_id`, `root_node_id`, `name`, `description`, `direct` and `revision`. PATCH `operation: set_namespace_access` with a `resource` containing `kind: filesystem_namespace` and `namespace_id`, the policy revision as `expected_revision`, and `access` (`read`, `read_write` or `none` to clear). Only this group’s namespace access changes. Node shares, metadata and other principals are untouched.

**`/tool-exposure`** returns explicit connector `overrides` as `{provider_key, mode}` and configurable built-in `providers`. Without settings access, `providers` is empty. Each built-in includes `name`, `key`, `display_name`, `modes`, `group_overrides` (whether overrides are supported), deployment-aware `default_mode`, this group’s `mode` and provider `revision`. PATCH one built-in using its `key` as `provider_key`, `revision` as `expected_revision` and a supported `mode`. Use `inherit` to remove the override. Defaults and other groups’ overrides are preserved. Change connector overrides through `/connector-grants` only.

Separate PATCH requests commit independently. Keep successful changes acknowledged if a later request conflicts; review unsaved edits against their original revisions. After a 204, reload affected views and revisions. If refresh fails, retry the read, not the write. A deleted instance returns 404 on GET and 409 with `detail.code: group_instance_changed` on PATCH. Select the new registration explicitly; never replay a draft by name.

## Files

Agent tokens cannot authenticate to `/api/me`. For token-based file operations and transfers use [public MCP](built-in-tools.md#filesystem-tools). Requests act with the current identity’s permissions. IDs are UUIDs: use the ones the API returns.

| Method | Path | Does |
| --- | --- | --- |
| `POST` | `/api/me/filesystem/home` | Return your personal namespace, creating it if needed |
| `GET` | `/api/me/filesystem/namespaces` | List the namespaces you can access |
| `GET` | `/api/me/filesystem/shared-with-me` | List items shared explicitly with you or your groups, excluding items you own |
| `POST` | `/api/me/filesystem/nodes/{parent_id}/directories` | Create a folder. The returned node includes top-level `inheritance` |
| `PATCH` | `/api/me/filesystem/nodes/{id}` | Rename, move, or change metadata. Send the current revision in `If-Match` |
| `GET` | `/api/me/filesystem/nodes/{id}/access` | List an item's shares. Returns an `ETag` |
| `PUT` | `/api/me/filesystem/nodes/{id}/access` | Replace an item's shares for one `recipient_type`: `group`, `user` or `managed`. Send the `ETag` in `If-Match` |
| `PUT` | `/api/me/filesystem/nodes/{id}/access/inheritance` | Change inheritance as the folder owner. Send the policy `ETag` in `If-Match` |
| `GET` | `/api/me/filesystem/nodes/{id}/access/recipients` | Search for groups, users or managed recipients (`query`, optional `recipient_type`) |

### Item shares

You need `discover` and `share` on a non-root item. Both GET routes default to all recipient types. Policy responses include `managed_kinds`, the sorted list of recipient kinds with a sharing directory, even when filtered to groups.

For `recipient_type=managed`, send `grants` containing the complete editable set across all kinds, not just the search results. Each grant takes `recipient: {type: "managed", target: {kind, target_id}}`, a nonempty `permissions` array drawn from `discover`, `read`, `write`, `delete` and `share`, and optional `recursive`. Copy both target fields exactly and omit the display `label`. Omission of `recursive` preserves an existing folder setting and defaults to true for a new folder share. Files always use false.

Omitting an editable grant removes it. Protected grants and other recipient types remain unchanged. Do not resubmit `blocked_recipients`. Invalid or duplicate targets return `422`; an unavailable directory returns `503`.

### Folder permissions

On creation, send `inheritance` alongside `name`, not in metadata. Omission means `inherit`. Only folders inside shared namespaces can use `independent`. Unknown values and `null` are invalid. An independent folder is created with the caller as owner and no other grants. See [how inheritance affects access and moves](../use/files.md#manage-access-to-a-shared-folder-separately).

Access policy responses include `inheritance` (`inherit` or `independent`, or `null` for ineligible items) and the boolean `can_edit_inheritance`. Only the exact folder owner can change the mode, even if another caller can manage shares. Send only `{"inheritance":"independent"}` or `{"inheritance":"inherit"}` to the inheritance endpoint. Success returns the authorized policy view and its `ETag`. Changing mode preserves explicit grants; replacing grants never changes mode.

Both access writes require the strong `ETag` from the access policy, not the node revision. It covers inheritance, grants across all filters, recipient bindings, eligibility and available kinds. A change invalidates both kinds of editor. A no-op with a current tag preserves it. Missing `If-Match` returns `428`; malformed tags return `422`. Missing, hidden and unauthorized targets return `403`. On `412`, reload the policy and review the changes before retrying.

### Shared namespace administration

Administrators manage shared namespaces:

| Method | Path | Does |
| --- | --- | --- |
| `GET` | `/api/admin/filesystem/namespaces` | List shared namespaces, including grants and revisions |
| `POST` | `/api/admin/filesystem/namespaces` | Send `name` and optional `description`. Returns 201 with no grants |
| `PUT` | `/api/admin/filesystem/namespaces/{namespace_id}` | Send `name` and `expected_revision`. To edit the description, also send `description` and `expected_root_revision` |

Omit the description to preserve it or send an empty string to clear it. A stale policy or root revision returns 409 without a partial update. Both writes return the full namespace view, but reject extra request fields, including `groups` or `access_changes` even when empty, with 422. Metadata edits preserve grants and ownership.

Change access separately through [the selected group’s filesystem grants](#group-grants) using the current policy revision. If that PATCH conflicts, the metadata stays saved. Reload before reviewing the grant; do not replay either write automatically. [Admin MCP](built-in-tools.md) can commit metadata and instance-bound `namespace.access_changes` together.

To remove an empty shared namespace, use a [deletion review](#group-shared-namespace-and-skill-source-deletion).

On `412` or a revision conflict, reload the resource and review the current state before submitting a new change. Add `?delivery=stream` to a content download to receive the bytes from Umbod instead of a redirect to S3.

### Upgrading deployments

Before enabling independent folder creation or mode changes, drain all incompatible API, MCP and event delivery processes, including workers handling webhook retries. Upgrade every reader and verify storage readiness before resuming traffic. Older readers can apply namespace permissions inside an independent folder. Existing folders continue to inherit on upgrade.

Do not start incompatible readers against an upgraded database. Restoring inheritance can broaden access, and even restoring it on every folder does not undo the migration. Older versions reject the newer migration history. Do not bypass that check or edit migration records. Keep compatible readers running or, for a rollback, stop writes and restore a verified pre-upgrade backup with its matching application version, accounting for any changes since the backup.
