---
type: Software Module
title: Administrator tool catalogue
description: Shared tool listing and controls for native, downstream MCP, personal MCP and portable connectors.
---

# Composition

- [ToolCatalog](ToolCatalog.svelte) — Start here for connector tools. Callers supply controls, optional revision details and save actions.
- [Listing state](tool-catalog-state.svelte.ts) — Search, activation filters, counts and pagination over the caller's current drafts.
- [Administrator card](ToolCard.svelte) — Chooses description and schema defaults for the neutral tool card.
- [Invocation policy](InvocationPolicyControl.svelte) — Direct or approval selection with conflict feedback.
- [Policy drafts](invocation-policy-draft-state.svelte.ts) — Staged invocation changes and revision reconciliation.
- [Neutral presenters](../../domains/tools/README.md) — Shared identity and schema presentation without management controls.
- [Catalogue patterns](../../patterns/catalogues/README.md) — Reusable listing controls, scrolling and pagination.
- [Layout acceptance](../../../acceptance/admin-connector-tool-save-layout.test.ts) — Checks all connector views reuse the catalogue and keep save controls outside the scroll region.
