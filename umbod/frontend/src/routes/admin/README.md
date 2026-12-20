---
type: Software Module
title: Administration routes
description: Capability-checked administration layout, workspaces and compatibility redirects.
---

# Layout

- [Administration shell](./+layout.svelte) — Persistent navigation and account controls across administration sections.
- [Shell presentation](./admin-shell-presentation.ts) — Route-specific rail selection, content width and loading scope.
- [Administration authorization](./+layout.ts) — Authenticated profile loading and administration capability checks.
- [Layout tests](./layout.test.ts) — Capability denial, authenticated identity and preserved HTTP failures.
- [Administration entry](./+page.ts) — Redirect to the connector workspace.

# Workspaces

- [Agent diagnostics](./agent-diagnostics/+page.svelte) — Account-scoped pattern editing independent of Dashboard.
- [Portable review links](./(connector-workspace)/portable-connectors/+page.ts) — Validates complete revision pins and selects the exact connector without falling back to another row.
- [Portable connectors](./(connector-workspace)/portable-connectors/+page.svelte) — Configuration and Tools deep links, publication and activation for portable connectors in the shared inventory.
- [Access](./access/README.md) — Groups, shared namespaces, group permissions, and agent tokens.
- [Skill Sources](./skill-sources/+page.svelte) — Create and edit saved GitHub skill-source configuration.
- [System settings](./system-settings/+page.svelte) — Instance-wide filesystem, group mapping, reporting, portable connector and built-in tool exposure settings.

# Compatibility redirects

- [Diagnostic configuration](./insights/agent-behaviour/configuration/+page.ts) — Redirects legacy pattern and reporting bookmarks to their settings.
