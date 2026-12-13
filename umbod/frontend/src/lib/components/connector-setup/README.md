---
type: Software Module
title: Browser connector setup
description: Browser review for Portable HTTP setup and MCP handoff to Administration.
---

# Files

- [MCP review](./McpSetupReview.svelte) — Shows terminal status and explicit retry when the setup link cannot be verified.
- [MCP review state](./mcp-setup-review-state.svelte.ts) — Opens the Administration wizard for pending requests or the connector for existing registrations.
- [MCP review tests](./mcp-setup-review-state.test.ts) — Automatic navigation, explicit retry, existing registration, access checks and stale proposals.

- [ConnectorSetupPage.svelte](./ConnectorSetupPage.svelte) — Composes the proposal, approval controls and recovery actions.
- [Setup state](./http-setup-state.svelte.ts) — Edits suggested runtime values, omits configuration when no fields are requested and clears credentials on submission.
- [DOM tests](./connector-setup-page.dom.test.ts) — Review, configuration validation, exact approval payloads, credential clearing, cancellation, expiry and recovery.
