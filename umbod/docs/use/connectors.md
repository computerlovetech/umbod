---
description: Add an SDK or MCP connector, publish it, and grant groups access.
---

# Connectors

A connector gives agents access to tools, prompts or resources. You can grant capabilities to a group or [directly to a user](../self-host/operate.md#grant-access-to-one-user).

| You have | Add |
| --- | --- |
| An HTTP API | [An SDK connector](#add-an-api) |
| An MCP server | [An MCP connector](#add-an-mcp-server) |
| A connector source project | [A packaged SDK connector](../extend/build-a-connector.md) |

You need to be an administrator. Manage SDK connectors and downstream MCP servers in **Administration → Connectors**.

## Add an API

1. [Author an SDK connector](../extend/sdk-connector-http.md). An agent can use an OpenAPI document as a reference to select the operations and fields your tools need. Umbod does not import the document.
2. Validate and submit an SDK connector through administrator MCP or have an operator [deliver an installed connector](../self-host/operate.md#deliver-installed-sdk-connectors). Review the source and all declared HTTP operations before granting network access.
3. In **Administration → Connectors**, choose **Add connector** and select an SDK connector. Check whether it was installed or submitted through MCP, especially if names match. Open **Configuration**, complete the settings and set the HTTPS origin and authentication for each target. Save and check readiness before publishing.
4. Activate the tools, prompts, fixed resources or resource templates you want to offer and publish the connector.
5. In **Administration → Access → Permissions**, grant the group the individual capabilities it needs.

**Check:** sign in as a member of that group, [connect an agent](connect-agents.md), and confirm it can discover and use the granted capabilities. A connector with only prompts or resources needs no tools.

**Connector status:** `unconfigured` means no settings saved yet. `draft` means settings were saved, even an empty object, before first publication. `published` and `unpublished` reflect publication history, not readiness. Check readiness separately and use the available actions to configure, publish or unpublish. A missing binding can leave a published connector unavailable. The workspace shows the approved revision’s icon or initials, never a pending replacement.

**Test a saved connection:** If the active revision declares a test, save your changes, check readiness and choose **Test connection** in Configuration. This is separate from the offline settings check and can run before publication. Umbod makes at most one fixed GET to the saved target, without redirects or retries. Only a 2xx response succeeds. Targets requiring named token headers cannot use this test. The result does not change readiness or prove other operations work.

**Prompts and resources:** These run locally unless the operator [approves specific reads](../self-host/operate.md#approve-sdk-reads). Use the names and URIs from the client’s lists. Fill only declared template segments; do not add escapes, queries or fragments.

**File tools:** Use an MCP Apps client. Calling the tool with no arguments opens a picker; it does not run the handler. Select one nonempty PDF, JPEG, PNG, GIF or WebP file within the configured limit (10 MiB by default, `UMBOD_MCP_MAXIMUM_UPLOADED_FILE_BYTES`). The App submits the file, not a filesystem link or a tool argument. Ask approval binds the filename, media type, size and digest, not stored file bytes. Continue with the same file. If access or configuration changes, reopen the picker and obtain fresh approval.

### Review an installed connector

Check the distribution, directory, delivery generation and status in **Administration → Connectors**. Installed connectors have no editable draft. Administrators can configure them and review revisions even with draft authoring off.

**Current** means the delivered source matches the active revision, not that it is published. **Delivery failed** means the replacement is unavailable. **Update pending** means the active revision stays in use until you [review and apply the change](../extend/sdk-connector-http.md#update-a-published-connector). Publish the original revision first, even if an update has already arrived. Cancelling leaves it unchanged.

### Change settings or rotate credentials

In **Configuration**, edit the settings, destinations or credentials for an installed or MCP-authored connector. A reviewed public-settings change can retain an untouched binding only while the reviewed version, target and approved scope still match. Changes to authentication require explicit human confirmation in the GUI, even without secrets. Enter the complete set of fresh credentials for each replacement. Review the connector, active revision and all edits before confirming. Cancelling leaves the previous configuration in place. If the result is uncertain, check the review status before trying again.

Before publishing, you can save in stages. After publication, Umbod checks the full settings offline and requires every target to be locally ready, even if you only rotate a token. The previous configuration stays in use until all changes succeed together. This does not test the remote service. You do not need to republish, reactivate capabilities or renew grants.

### Remove a saved HTTP destination

**Removal interrupts access to the connector.** In **Configuration**, select the bindings to remove and check the targets before confirming. On a published connector, review removals separately from settings and replacements. To rotate credentials without interrupting access, replace them instead.

Removal permanently deletes the selected destinations and credentials from Umbod, not the target declarations. Revoke credentials separately at the provider if needed. If published, the connector stays published but unavailable. Restore all missing targets and fix any other configuration issues in one reviewed save to resume access without republishing.

## Add an MCP server

First choose how users reach the server:

| | Shared | Personal |
| --- | --- | --- |
| Account on the server | One, set up by you | Each user signs in with their own |
| Tools | You choose which are active | You activate one revision per tool. Each user's account must offer that revision |
| User setup | None | **Enable access**, then **Sign in** |

### Shared

1. Start adding an MCP server and choose **Shared**.
2. Find the server in the MCP Registry or enter its endpoint URL. Add the shared credentials.
3. Review the endpoint and authentication, then save. Umbod checks the connection and discovers tools before saving. Activate the tools you want to offer.
4. Publish the connector.
5. In **Administration → Access → Permissions**, grant a group the connector and its tools.

Changing a shared endpoint or credentials unpublishes the connector on success. Review the newly discovered tools before publishing again. If you edit the server details and connection together, a failed check leaves both unchanged. Correct the endpoint or credentials, or retry later if the server is unavailable. If you did not receive a save result, reload the connector before retrying.

When reviewing an agent’s proposed update, you can correct the destination, authentication method or header. Choose **Review changes** and check where Umbod will send credentials. This does not contact the server. Enter a fresh token only for replacement, then confirm the update. Replacing or removing saved credentials is permanent. If you edit the connection again, review it again and re-enter any replacement token. Shared OAuth can only be kept at the existing endpoint.

### Personal

If an agent [prepares a new connector](../reference/built-in-tools.md#create-a-personal-oauth-connector) or [proposes an OAuth change](../reference/built-in-tools.md#edit-a-personal-oauth-policy), Umbod opens a trusted embedded review when available. Otherwise, follow **Finish connector setup** to the authenticated workspace. Enter client IDs and secrets only there, never in chat. If the review is lost, resume it in the original app or browser. If a save result is uncertain, check status instead of saving again.

An edit takes three agent calls: `read_connector_configuration` gets the connector and policy revisions (`setup.revision` and `setup.personal_oauth.policy.revision`), `update_connector_configuration` proposes the change, and `read_setup` checks the result once after you finish. An empty proposal (`personal_oauth: {}`) leaves the changes to you; `requested_scopes: []` proposes removing all scopes. Check the locked endpoint and compare the saved issuer, scopes and client with the proposed values. Correct them before confirming.

**Replacing the policy unpublishes the connector. All connected users must sign in again.** Saving the same non-confidential settings preserves publication and connections. A saved change can still fail its automatic OAuth check. Resolve any issues before publishing again.

To set up a connector yourself:

1. Start adding an MCP server and choose **Personal**.
2. Find the server in the MCP Registry or enter its name and endpoint URL. These cannot be changed later.
3. Choose how Umbod registers with the server's OAuth provider:

    | Option | Use when |
    | --- | --- |
    | **Automatic registration** | The provider supports dynamic client registration |
    | **Use an existing client ID** | You registered a public client yourself |
    | **Use an existing client ID and secret** | You registered a confidential client yourself |

    With an existing client, register the callback URI Umbod shows you with the provider.

4. Save the settings. Umbod checks OAuth automatically without signing anyone in. Review any suggested issuer or scopes before changing the settings. If the provider times out, check again without saving or re-entering the secret. If Umbod asks you to refresh, reload the saved connector instead of submitting it again.
5. Once OAuth is ready, publish the connector. In **Administration → Access → Permissions**, grant the group access to the connector. This lets members connect, but does not grant any tools.
6. Have a group member open **Connectors**, choose **Enable access**, and sign in. Umbod discovers tools through that member's account. You do not need your own account on the server to review them.
7. In **Administration → Connectors**, review the tools discovered across accounts and activate the ones you want to offer. New tools start disabled.
8. In **Administration → Access → Permissions**, grant each group the tools it may use. A tool grant does not replace the connector grant.

**Check:** as a connected group member, list tools through your agent. You should only see active tools your groups may use and your account supplies.

If accounts offer different versions of a tool, review the contracts before switching. Activating a new revision replaces the old one for everyone but keeps group permissions. Users whose accounts still offer the old revision lose access to that tool. Changes to a title or description alone do not require reactivation.

If a tool disappears from every account, it is unavailable. Its settings are preserved in case the same revision returns.

Self-hosting? Personal connectors need [one extra setting](../self-host/operate.md#personal-connectors).

## Choose how agents find tools

All connectors and built-in tools inherit the [deployment default](../self-host/operate.md), initially **Direct**. Connectors with file upload tools always use Direct. Even a disabled or ungranted SDK upload forces Direct exposure for every tool in that connector. This does not bypass Ask.

**Ask** requires human approval. A client using an agent token cannot discover or run an Ask tool, even with a direct or inherited grant. For an SDK file tool, this also hides its picker, submission tool and app resource. A signed-in user with access can still find the tool and approve a call. After a policy change, a client may briefly list an outdated tool, but Umbod checks the current policy before execution.

Open **Administration → Access → Permissions → Tool exposure**. Select a group in the sidebar. Choose **Use default** to follow future changes to the deployment default, or select **Direct**, **Deferred** or **Code Mode** for this group. Choose **Save changes**. Connector overrides save together, then built-in providers save individually. A later conflict does not undo earlier saves. Check which changes succeeded and review only the outstanding edits. If the view fails to refresh, reload rather than saving again.

Under **Permissions → Connectors**, use the access switch where connector access is available. Under **Capabilities**, select individual items, all items on a tab or all current capabilities across tabs. **Resources** includes resource templates. Search limits the tab’s select and clear actions to matches; the connector-wide checkbox always covers all tabs. Bulk selection covers only currently listed capabilities.

For **SDK connectors**, whether installed or submitted through MCP, grant each capability by kind and key. A tool and prompt sharing a name need separate grants. Resources use the declared URI or template, not a display name or a single substituted URI. **Select all** grants only the displayed capabilities. Older connector-wide grants no longer authorize access. Existing individual grants survive a revision switch; new capabilities start disabled and ungranted. You can stage individual grants for the active revision before activation, readiness or publication. They grant no early access and cannot target a pending addition. Activation alone does not give a group access.

Choose **Save permissions** to apply connector access and capability grants.

The setting applies to **one configured connector**, not every connector of its type or an individual tool. Each group inherits the deployment default unless you override it. Changing the mode does not activate tools, grant access or bypass approvals.

| Mode | How the agent finds the tool | How the agent calls it |
| --- | --- | --- |
| Direct (default) | `tools/list` | By name |
| Deferred | `search_tools` | `execute_tool` |
| Code Mode | `search_tools` | Inside `execute_code` |

A single search can return both Deferred and Code Mode tools. Direct tools appear only in the tool list.

When an agent inherits a mode, each group granting that tool contributes its choice or, if none is set, the deployment default. If several groups grant access to the same tool, Umbod chooses one mode for that tool: **Direct wins over Deferred, and Deferred wins over Code Mode**. A group that does not grant the tool has no say in its mode. See [how overlapping grants work](../reference/built-in-tools.md#connector-discovery-and-execution).

### Override a connector for one agent

In **Access → Permissions → Tool exposure**, select **Agents** and choose the [agent identity](../self-host/operate.md#mcp-agent-tokens). A direct grant gives access, not necessarily **Direct** mode. With no granting groups, the tool uses the deployment default unless you override it.

1. Inspect the saved route for each tool. You can see direct grants, which groups grant that exact tool and how each group contributes. Tools on the same connector can inherit different modes.
2. Choose a mode for the connector and save. Agent overrides start **off**. Saving while off stages your choices without changing any routes.
3. Enable overrides and save to apply them to all eligible tools on the selected connectors, including tools granted later. The agent's choice takes precedence over group modes, but cannot override mandatory Direct. Refresh the client's tool list and search results. The same token works.

Turn overrides off to restore inherited routes without losing your choices. Choose **Inherit** to remove a choice; resetting all choices does not turn overrides off. If a connector becomes unavailable or the agent loses access, its saved choice can be kept or reset. It applies again if access returns while overrides are enabled. Permanent connector deletion removes the choice.

If a save conflicts, reload and review the latest grants and saved routes before reapplying your edits. To stop access, remove the grants, not the override.

## Map provider groups

OAuth sign-ins need saved mappings for ordinary group access, even when a provider claim value matches an Umbod group ID. See [Map provider values to Umbod groups](../self-host/operate.md#map-provider-values-to-umbod-groups) for setup and upgrade instructions.

## Change or remove access

| Action | Effect |
| --- | --- |
| Remove a grant or unpublish | Users lose the tools immediately unless another grant still allows access to a published tool. Their accounts on the server are not signed out |
| Change OAuth settings on a Personal connector | Every user must sign in again |
| Delete a connector | Permanently remove its saved configuration and credentials, including all users’ connections for a Personal connector |

### Delete a connector

Installed SDK connectors cannot be deleted here. Ask the operator to [withdraw the selection](../self-host/operate.md#deliver-installed-sdk-connectors) instead. This preserves settings and grants.

For other deletable connectors, remove all group grants for the connector in **Administration → Access → Permissions**. Unpublishing alone does not remove grants.

In **Administration → Connectors**, select the Shared, Personal or MCP-authored SDK connector and choose **Delete**. Check the connector and the effects shown in the review. Only approval deletes the connector. If the connector changes or the review expires, start a new review. If the result is uncertain, check the review status before taking further action.

## When a user cannot see or use a tool

First check [the exposure mode](#choose-how-agents-find-tools). A tool missing from `tools/list` may be available through `search_tools`. If neither returns it, check in this order:

1. The connector is published.
2. The user has a direct or current group grant in **Administration → Access → Permissions**.
3. For SDK connectors and MCP servers: the tool is active and the user has permission to use it directly or through a current group.
4. For Personal: the user also has explicit connector access, chose **Enable access**, signed in and discovered the active revision. If discovery failed, choose **Retry loading tools**.
5. The sign-in has not expired. Umbod does not renew it silently: the user chooses **Renew access** or signs in again.

**Disconnect** removes a user's saved sign-in from Umbod. It does not revoke the token at the provider. Do that in the provider's own connected-apps settings.
