---
type: Software Module
title: Browser connector setup
description: Browser review for SDK and MCP connector setup, changes and registration.
---

# Files

- [Shared setup fields](../domains/connectors/setup/README.md) — Host-independent inputs composed here with browser-only credentials and actions.
- [Setup frame](./SetupFrame.svelte) — SDK setup layout, recovery, page hide cleanup and restoration.
- [MCP review](./McpSetupReview.svelte) — Edits public authentication settings, reviews the effective proposal and collects consent and fresh credentials only for approval.
- [MCP review state](./mcp-setup-review-state.svelte.ts) — Reprepares public edits, checks version freshness and keeps rejected connections editable without storing tokens.
- [MCP configuration tests](./mcp-setup-review.dom.test.ts) — Versioned correction, local metadata, consent, credential isolation, endpoint locking and recovery.
- [MCP review tests](./mcp-setup-review-state.test.ts) — Automatic navigation, explicit retry, existing registration, access checks and stale proposals.

- [ConnectorSetupPage.svelte](./ConnectorSetupPage.svelte) — Composes the proposal, approval controls and optional publication after a confirmed save.
- [Setup state](./sdk-setup-state.svelte.ts) — Reviews settings and HTTP targets, recovers uncertain saves and offers first publication only for unpublished connectors.
- [Setup targets](./setup-targets.ts) — Registers typed review components and creates isolated drafts on each browser review.
- [HTTP setup drafts](./http-setup-draft.ts) — Builds approvals, maps validation failures and retains only non-secret destinations for retries.
- [HTTP setup targets](./HttpSetupTargets.svelte) — Composes destination and credential fields for the reviewed HTTP targets.
- [Target draft](./target-draft.svelte.ts) — Validates each named token and clears all write-only credentials when the destination or authentication changes.
- [DOM tests](./connector-setup-page.dom.test.ts) — Review, configuration validation, exact approval payloads, credential clearing, cancellation, expiry, recovery and explicit publication.
