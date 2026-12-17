---
description: Add a portable or MCP connector, publish it, and grant groups access.
---

# Connectors

A connector gives agents tools from an API or an MCP server. Every connector follows the same three steps: add it, publish it, and grant a group access. Nothing is visible to anyone until all three are done.

| You have | Add |
| --- | --- |
| An HTTP API | [A portable connector](#add-an-api) |
| An MCP server | [An MCP connector](#add-an-mcp-server) |
| A need for trusted code or custom dependencies | [A native connector plugin](../extend/build-a-connector.md) |

You need to be an administrator. Manage submitted connectors and MCP servers in **Administration → Connectors**.

## Add an API

1. Use the SDK to [author a portable connector](../extend/portable-connector-http.md). An agent can use an OpenAPI document as a reference to select the operations and fields your tools need. Umbod does not import the document.
2. Validate and submit the connector through administrator MCP. Review the source and all declared HTTP operations before granting network access.
3. Open **Configuration** and set the HTTPS origin and authentication for each target.
4. Activate the tools you want to offer and publish the connector.
5. In **Administration → Access → Permissions**, grant a group access to the connector and its tools.

**Check:** sign in as a member of that group, [connect an agent](connect-agents.md), and confirm it can [find the tools](#choose-how-agents-find-tools).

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
3. Discover the tools and activate the ones you want to offer.
4. Publish the connector.
5. In **Administration → Access → Permissions**, grant a group the connector and its tools.

### Personal

1. Start adding an MCP server and choose **Personal**.
2. Find the server in the MCP Registry or enter its name and endpoint URL. These cannot be changed later.
3. Choose how Umbod registers with the server's OAuth provider:

    | Option | Use when |
    | --- | --- |
    | **Automatic registration** | The provider supports dynamic client registration |
    | **Use an existing client ID** | You registered a public client yourself |
    | **Use an existing client ID and secret** | You registered a confidential client yourself |

    With an existing client, register the callback URI Umbod shows you with the provider.

4. Publish the connector.
5. In **Administration → Access → Permissions**, grant the group access to the connector. This lets members connect, but does not grant any tools.
6. Have a group member open **Connectors**, choose **Enable access**, and sign in. Umbod discovers tools through that member's account. You do not need your own account on the server to review them.
7. In **Administration → Connectors**, review the tools discovered across accounts and activate the ones you want to offer. New tools start disabled.
8. In **Administration → Access → Permissions**, grant each group the tools it may use. A tool grant does not replace the connector grant.

**Check:** as a connected group member, list tools through your agent. You should only see active tools your groups may use and your account supplies.

If accounts offer different versions of a tool, review the contracts before switching. Activating a new revision replaces the old one for everyone but keeps group permissions. Users whose accounts still offer the old revision lose access to that tool. Changes to a title or description alone do not require reactivation.

If a tool disappears from every account, it is unavailable. Its settings are preserved in case the same revision returns.

Self-hosting? Personal connectors need [one extra setting](../self-host/operate.md#personal-connectors).

## Choose how agents find tools

In **Administration → Connectors**, open the connector’s actions menu and select **Default tool exposure**. Saving or resetting the default leaves explicit group overrides unchanged.

To configure a group, open **Administration → Access → Permissions → Connectors**, select the group and expand a connector. Choose **Use default** to follow the connector now and after future default changes, or choose **Direct**, **Deferred** or **Code Mode** for this group. The mode applies only to tools.

Use the access switch for connector access. Under **Capabilities**, select individual items, all items on a tab or all current capabilities across tabs. **Resources** includes resource templates. Search limits the tab’s select and clear actions to matches; the connector-wide checkbox always covers all tabs. Bulk selection covers only currently listed capabilities.

For Portable connectors, the access switch grants **all current and future tools**. To grant only specific tools, expand the connector and select them individually instead. Unchecking a tool under a connector-wide grant replaces that grant with individual grants for the remaining listed tools.

Choose **Save permissions** to apply access, capability grants and group exposure changes together. If another administrator changes exposure first, nothing is saved. Review the refreshed modes and reapply your overrides. If the stored grants also changed, review and reapply your grant changes too.

The setting applies to **one configured connector**, not every connector of its type or an individual tool. Each group inherits the connector’s default unless you override it. Changing the mode does not activate tools, grant access or bypass approvals.

| Mode | How the agent finds the tool | How the agent calls it |
| --- | --- | --- |
| Direct (default) | `tools/list` | By name |
| Deferred | `search_tools` | `execute_tool` |
| Code Mode | `search_tools` | Inside `execute_code` |

A single search can return both Deferred and Code Mode tools. Direct tools appear only in the tool list.

If several groups grant access to the same tool, Umbod chooses one mode for that tool: **Direct wins over Deferred, and Deferred wins over Code Mode**. A group that does not grant the tool has no say in its mode. See [how overlapping grants work](../reference/built-in-tools.md#connector-discovery-and-execution).

## Map provider groups

OAuth sign-ins need saved mappings for ordinary group access, even when a provider claim value matches an Umbod group ID. See [Map provider values to Umbod groups](../self-host/operate.md#map-provider-values-to-umbod-groups) for setup and upgrade instructions.

## Change or remove access

| Action | Effect |
| --- | --- |
| Remove a group grant or unpublish | Users lose the tools immediately. Their accounts on the server are not signed out |
| Change OAuth settings on a Personal connector | Every user must sign in again |
| Delete a connector | Remove its group grants first, or deletion is blocked |

## When a user cannot see or use a tool

First check [the exposure mode](#choose-how-agents-find-tools). A tool missing from `tools/list` may be available through `search_tools`. If neither returns it, check in this order:

1. The connector is published.
2. The user's group has a grant in **Administration → Access → Permissions**.
3. For MCP servers: the tool is active and the user's groups have permission to use it.
4. For Personal: the user also has explicit connector access, chose **Enable access**, signed in and discovered the active revision. If discovery failed, choose **Retry loading tools**.
5. The sign-in has not expired. Umbod does not renew it silently: the user chooses **Renew access** or signs in again.

**Disconnect** removes a user's saved sign-in from Umbod. It does not revoke the token at the provider. Do that in the provider's own connected-apps settings.
