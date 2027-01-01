---
description: What Umbod is and where to start.
---

# Umbod documentation

Umbod gives your AI agents one MCP endpoint for your company's APIs, MCP servers, and shared files. An administrator decides which tools exist and which groups can use them.

## Start here

| You want to | Go to |
| --- | --- |
| Run a single-user workspace with Docker, pip, or uv | [Try it locally](self-host/local.md) |
| Deploy Umbod for your organization with Helm on Kubernetes | [Install for a team](self-host/install.md) |
| Set up a workspace that is already running | [Set up a workspace](#set-up-a-workspace) |

## Set up a workspace

These steps work for both the packaged Local mode app and configured deployments.

1. [Add a connector](use/connectors.md) for an API or an MCP server, and grant a group access.
2. [Connect an agent](use/connect-agents.md) and check that it sees the tools.
3. Optional: [share files](use/files.md) between people and agents.
4. Optional: [see what agents do](use/dashboard.md).

## How it fits together

| Term | Meaning |
| --- | --- |
| Connector | A source of tools, prompts or resources: an [SDK connector](extend/build-a-connector.md) delivered by package or MCP, or a downstream MCP server. |
| Group | An Umbod group used to assign permissions. [Provider claim values must be mapped to Umbod groups](self-host/operate.md#map-provider-values-to-umbod-groups). |
| Administrator | A member of the configured administrator group. Sees **Administration** in the workspace. |
| Namespace | A file workspace: personal (**My files**) or shared with groups. |
| MCP endpoint | The one URL agents connect to: `https://<your-umbod-host>/mcp`. |

## For agents

Every page is also published as Markdown: replace the trailing `/` of its URL with `.md`. <a href="llms.txt"><code>llms.txt</code></a> lists all pages, and <a href="llms-full.txt"><code>llms-full.txt</code></a> holds them in one file.

## Early beta

Chart `{{ release.chartVersion }}` and images `{{ release.imageTag }}`. The chart defaults to one core replica with SQLite and does not support high availability. [Review the migration steps before upgrading](self-host/operate.md#application-database-migrations). Ask questions on [Discord](https://discord.gg/Njy4GnurpE) or read the [source on GitHub](https://github.com/computerlovetech/umbod).
