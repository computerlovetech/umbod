---
type: Software Module
title: Browser connector setup
description: Browser-only review and approval of one proposed Portable HTTP target.
---

# Files

- [ConnectorSetupPage.svelte](./ConnectorSetupPage.svelte) — Composes the proposal, approval controls and recovery actions.
- [Setup state](./http-setup-state.svelte.ts) — Owns the editable draft, expiry, disposal and reconciliation of uncertain writes. Opens the confirmed connector through the route callback.
- [DOM tests](./connector-setup-page.dom.test.ts) — Review, explicit approval, credential clearing, cancellation, expiry and recovery.
