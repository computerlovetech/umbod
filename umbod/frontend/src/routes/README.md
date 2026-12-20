---
type: Software Module
title: "Routes"
description: "Static SvelteKit SPA layouts, browser loaders and page composition."
---

# Files

- [+error.svelte](./+error.svelte) — Access and load failure presentation.
- [+layout.svelte](./+layout.svelte) — Application layout.
- [+layout.ts](./+layout.ts) — SPA configuration loader.
- [+page.ts](./+page.ts) — Dashboard entry redirect.
- [admin/](./admin/README.md) — Capability-checked administration layout, workspaces and compatibility redirects.
- [Workspace routes](./(workspace)/README.md) — Persistent user sidebar, access lifetime and child pages without URL prefixes.
- [Skill source review](./setup/skills/[setupId]/+page.svelte) — Administrators review and explicitly save or cancel a proposed skill source without previewing it.
- [Native setup review](./setup/native/[setupId]/+page.svelte) — Reviews installed connector settings and opens the connector on confirmation.
- [MCP setup review](./setup/mcp/[setupId]/+page.svelte) — Automatically opens the Administration endpoint review by setup ID or the registered shared or personal connector.
- [Connector setup review](./setup/[setupId]/+page.svelte) — Reviews a Portable HTTP setup and replaces the history entry with the configured connector on confirmation.
- [Dashboard preview](./dashboard/preview/+page.svelte) — Standalone sample-data frame outside the authenticated workspace group.
- [error.test.ts](./error.test.ts) — Route error presentation tests.
- [navigation.test.ts](./navigation.test.ts) — Route navigation tests.

# Architecture

- [ADR-004: One Backend API and a Thin Desktop Boundary](../../../project/architecture-records/ADR-004-single-backend-api-and-desktop-boundary.md) — Backend API ownership.
