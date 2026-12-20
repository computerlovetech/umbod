---
type: Software Module
title: Administration components
description: Actor-owned administration views and shared administration controls.
---

# Workspaces

- [Insights](./insights/README.md) — Identity-scoped composition for behaviour findings, diagnostic patterns and log analytics.
- [Agent behaviour](./agent-behaviour/README.md) — Definition forms and self-reported diagnostic report inspection.
- [Log analytics](./analytics/README.md) — Administrator query form and results table.
- [MCP connectors](./downstream-mcp-connectors/README.md) — Shared and personal MCP workspaces and capability controls.
- [Portable connectors](./portable-connectors/README.md) — Portable connector workspace with configuration, publication, and tool activation.
- [Personal MCP administration](./personal-mcp-servers/README.md) — Policy editing and pre-publication OAuth setup.
- [Group management](./groups/README.md) — Central administrator group catalogue forms.
- [Agent tokens](./agent-tokens/README.md) — Agent token inventory and lifecycle dialogs.
- [Skill Sources](./skill-sources/SkillSourcesScreen.svelte) — Source inventory, unsupported providers and discovery-gated GitHub workflows.
- [Group permissions](./group-permissions/README.md) — Persistent permissions workspace and tab editors.
- [Shared namespaces](./filesystem/README.md) — Namespace metadata and revision-safe group access management.
- [System settings](./system-settings/SystemSettingsContent.svelte) — Instance-wide filesystem, portable connector, group mapping and reporting settings.
- [Built-in icons](./tool-exposure/BuiltInIcon.svelte) — Area icons used in the group exposure list.
- [Provider catalogue](./tool-exposure/provider-catalogue.svelte.ts) — Revisioned built-in policies and access handling for group overrides.
- [Exposure modes](./tool-exposure/tool-exposure-state.svelte.ts) — Mode labels and supported options for group selection.

# Shared controls

- [Administration controls](./shared/README.md) — Reusable selection, form and layout controls.
- [Skill source identity](./skill-sources/SkillSourceIdentity.svelte) — GitHub icon, name and repository reference shared by Skill Sources and Permissions.
- [Skill source revision](./skill-sources/SkillSourceRevision.svelte) — Provider and configuration revision shared by Skill Sources and Permissions.
- [Connector workspace frame](./connectors/ConnectorWorkspaceFrame.svelte) — Persistent connector sidebar and route-owned detail pane.
- [Unified connector workspace](./connectors/UnifiedConnectorWorkspace.svelte) — Connects each connector kind's selection and actions to the shared workspace.
- [Connector list empty state](./connectors/ConnectorListEmptyState.svelte) — Sidebar placeholder for an empty mixed connector inventory.
- [Tool catalogue](./tools/README.md) — Standard connector tool listing, management controls and policy drafts.
