---
type: Software Module
title: "Browser administration operations"
description: "Typed browser mutation dispatch for administration forms."
---

# Files

- [browser-submit.ts](./browser-submit.ts) — Form operation dispatcher.
- [browser-submit.test.ts](./browser-submit.test.ts) — Submit lifecycle tests.
- [capabilities.ts](./capabilities.ts) — Converts connector drafts to capability operations and reconciles failures.
- [connectors.ts](./connectors.ts) — Native saves and optional checks with separate revision-aware feedback.
- [contracts.ts](./contracts.ts) — Operation results and failures.
- [downstream-mcp-connectors.ts](./downstream-mcp-connectors.ts) — Saves shared MCP connection and metadata edits in one PUT, keeping metadata-only PATCH and discovery independent.
- [group-permissions.ts](./group-permissions.ts) — Permission group registration and deletion forms.
- [operation-state.svelte.ts](./operation-state.svelte.ts) — Submission feedback state.
- [operation-state.test.ts](./operation-state.test.ts) — Feedback lifetime tests.
- [operations.test.ts](./operations.test.ts) — Mutation handler tests.
