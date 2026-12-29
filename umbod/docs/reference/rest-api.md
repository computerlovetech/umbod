---
description: Umbod REST endpoints for personal access tokens, group grants, and files, and where to find the full OpenAPI contract.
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

Send `PATCH` to the same URL. This example keeps a Direct deployment default and selects Code Mode for one group. Replace `accounting` with a registered group ID.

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

The operation replaces the group overrides. Send the inspected `policy.mode` unchanged; a different default is rejected. To reset the overrides, send an empty `groups` object with the current revision. An unchanged policy keeps its revision. On HTTP 409, review `detail.current` before retrying. SDK connectors with file-upload tools require Direct mode for the default and every group. Even an inactive SDK upload sets `direct_only` for the whole connector. Inherited exposure resolves to Direct; incompatible explicit overrides are rejected even without grant changes.

Changes apply to running workers without a restart and never grant permissions. See [discovery and execution](built-in-tools.md#connector-discovery-and-execution) for how overlapping grants combine.

Built-in provider exposure has its own revision and is separate from system settings edits. List providers with `GET /api/admin/system-settings/internal-providers`. Use `GET` and `PATCH` on `/api/admin/system-settings/internal-providers/{name}/exposure`, using a provider name from the list. Send the single `set_tool_exposure` operation directly, without the `operations` array. The group editor sends the `Group-Instance` header from the group grants read; a deleted or replaced group returns HTTP 409. The response is `{"exposure":{"revision":…,"policy":…}}`.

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
| `POST` | `/api/me/filesystem/nodes/{parent_id}/directories` | Create a folder. The returned node includes top-level `inheritance` |
| `PATCH` | `/api/me/filesystem/nodes/{id}` | Rename, move, or change metadata. Send the current revision in `If-Match` |
| `GET` | `/api/me/filesystem/nodes/{id}/access` | List an item's shares. Returns an `ETag` |
| `PUT` | `/api/me/filesystem/nodes/{id}/access` | Replace an item's shares for `recipient_type=group` or `user`. Send the `ETag` in `If-Match` |
| `PUT` | `/api/me/filesystem/nodes/{id}/access/inheritance` | Change inheritance as the folder owner. Send the policy `ETag` in `If-Match` |
| `GET` | `/api/me/filesystem/nodes/{id}/access/recipients` | Search for groups and users to share with (`query`, optional `recipient_type`) |

### Folder permissions

On creation, send `inheritance` alongside `name`, not in metadata. Omission means `inherit`. Only folders inside shared namespaces can use `independent`. Unknown values and `null` are invalid. An independent folder is created with the caller as owner and no other grants. See [how inheritance affects access and moves](../use/files.md#stop-inheriting-permissions-in-a-shared-folder).

Access policy responses include `inheritance` (`inherit` or `independent`, or `null` for ineligible items) and the boolean `can_edit_inheritance`. Only the exact folder owner can change the mode, even if another caller can manage shares. Send only `{"inheritance":"independent"}` or `{"inheritance":"inherit"}` to the inheritance endpoint. Success returns the authorized policy view and its `ETag`. Changing mode preserves explicit grants; replacing grants never changes mode.

Both access writes require the strong `ETag` from the access policy, not the node revision. It covers inheritance and all grants across recipient filters. A change to either invalidates both kinds of editor. A no-op with a current tag preserves it. Missing `If-Match` returns `428`; malformed tags return `422`. Missing, hidden and unauthorized targets return `403`. On `412`, reload the policy and review the changes before retrying.

### Shared namespace administration

Administrators manage shared namespaces:

| Method | Path | Does |
| --- | --- | --- |
| `GET`, `POST` | `/api/admin/filesystem/namespaces` | List and create |
| `PUT` | `/api/admin/filesystem/namespaces/{namespace_id}` | Replace the name and group access. Send `expected_revision` |

To remove an empty shared namespace, use a [deletion review](#group-shared-namespace-and-skill-source-deletion).

On `412` or a revision conflict, read the resource again and reapply your change. Add `?delivery=stream` to a content download to receive the bytes from Umbod instead of a redirect to S3.

### Upgrading deployments

Before enabling independent folder creation or mode changes, drain all incompatible API, MCP and event delivery processes, including workers handling webhook retries. Upgrade every reader and verify storage readiness before resuming traffic. Older readers can apply namespace permissions inside an independent folder. Existing folders continue to inherit on upgrade.

Do not start incompatible readers against an upgraded database. Restoring inheritance can broaden access, and even restoring it on every folder does not undo the migration. Older versions reject the newer migration history. Do not bypass that check or edit migration records. Keep compatible readers running or, for a rollback, stop writes and restore a verified pre-upgrade backup with its matching application version, accounting for any changes since the backup.
