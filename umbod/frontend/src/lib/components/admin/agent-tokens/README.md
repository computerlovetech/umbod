---
type: Software Module
title: Agents workspace
description: Administration inventory and lifecycle forms for public MCP agents.
---

# Source

- [Workspace](./AgentTokensWorkspace.svelte) — Shared record list with memberships, expiry, status, lifecycle actions and links to Permissions.
- [Dialog](./AgentTokenDialog.svelte) — Creation, membership repair, editing, rotation, revoke and delete confirmations, and one-time token disclosure.
- [State](./agent-tokens-state.svelte.ts) — Membership drafts, conflicts, mutation errors and transient secret handling.
- [Workspace tests](./agent-tokens.dom.test.ts) — Lifecycle interactions and one-time secret visibility.
