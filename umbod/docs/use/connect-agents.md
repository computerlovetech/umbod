---
description: Connect Codex, Claude Code, or any MCP client to Umbod and check that tools appear.
---

# Connect an agent

Each user connects their own agent. There are two ways: the installer for Codex and Claude Code, or the MCP endpoint for any other client.

## In Local mode

If you ran [`umbod local serve`](../self-host/local.md), use the MCP URL printed at startup and authorize the connection when your client asks. You do not sign in with a team account. Your agent must run on the same computer, and the same endpoint provides both regular and administrator tools.

## With the installer

1. Open **Getting started** in the workspace.
2. Choose your platform, then **Codex** or **Claude Code**.
3. Copy the command and run it in a terminal.
4. Restart the agent and open `/mcp`. In a team deployment, sign in with your Umbod account. In Local mode, authorize the connection instead.

**Check:** By default, the agent lists individual tools you can access. An MCP connection limited to selected groups excludes [direct user grants](../self-host/operate.md#grant-access-to-one-user). For Deferred and Code Mode tools, use `search_tools`. Both modes share the same search results. Each match’s `executors` field tells the agent whether to use `execute_tool` or `execute_code`. Direct tools do not appear in search. See [connector discovery and execution](../reference/built-in-tools.md#connector-discovery-and-execution).

The installer adds one Umbod MCP connection and two skills: `run-diagnostics` and `create-sdk-connector`. Installation needs no system administrator rights and stores no credentials.

To build an integration, ask your agent something like “Build a Slack integration that sends direct and channel messages.” The skill reads the connected instance’s authoring guide. Authoring must be enabled and requires Umbod administrator access. If your deployment uses a separate administrator MCP endpoint, connect to it for authoring.

| Platform | Requires |
| --- | --- |
| macOS, Linux, WSL | Bash, curl, Python 3.8 or newer |
| Windows | PowerShell 5.1 or newer |

To upgrade Codex, run the current command from **Getting started** again and restart the agent.

For Claude Code, use `/plugin` to uninstall the old Umbod plugin and remove its matching local `umbod-…` marketplace first. Leave other marketplaces in place. Then run the current **Getting started** command and restart Claude Code. The installer will not replace a plugin registered from another directory.

## With any MCP client

For a team deployment, add this URL as a remote HTTP MCP server and sign in when the client asks:

```text
https://<your-umbod-host>/mcp
```

## Send agent logs to Umbod

If **Set up telemetry** is shown in the installer, choose **With telemetry** before you copy the command. The command then contains a one-time credential, so do not share it. The terminal shows the exporter settings and asks before it saves them.

An administrator must [enable collection](../self-host/telemetry.md) first.

## If it does not work

| Symptom | Fix |
| --- | --- |
| Sign-in fails | Ask your administrator to check the public addresses and [sign-in routes](../self-host/install.md#3-put-a-sign-in-gateway-in-front) |
| No tools appear | Check your connection’s group selection and permissions. See [why a user cannot see a tool](connectors.md#when-a-user-cannot-see-or-use-a-tool) |
| A skill is missing | Start a new session and check that the plugin is enabled in `/plugins` |
| The installer stops with a conflict | An older Umbod connection or plugin exists. Remove it as the installer describes, then run the command again |
| `codex plugin` is not a command | Update Codex. The installer was verified with Codex CLI 0.167.0 |
