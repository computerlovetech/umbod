---
type: Component Index
title: Tools and catalogues
description: Choose a complete tool listing before composing individual cards, schemas or pagination controls.
---

# Administrator tool listings

- [ToolExposureEditor](../src/lib/components/admin/tool-exposure/ToolExposureEditor.svelte) — Edit connector defaults or built-in provider policies. Supply advertised modes and a group catalogue only when overrides are supported.

- [ToolCatalog](../src/lib/components/admin/tools/ToolCatalog.svelte) — Start here for every connector. Supply controls and optional details per tool; the connector owns saves, permissions and revision selection.
- [ToolCatalogState](../src/lib/components/admin/tools/tool-catalog-state.svelte.ts) — One per listing; provide current drafts for search, activation filters, counts and pagination.
- [ToolSaveBar](../src/lib/components/patterns/catalogues/ToolSaveBar.svelte) — Dirty/pending save-status strip with action content; use for unsaved tool, prompt, or resource catalogue changes.
- [InvocationPolicyControl](../src/lib/components/admin/tools/InvocationPolicyControl.svelte) — Direct/approval policy selector with conflict feedback; use for administrator-managed connector invocation policies.
- [Administrator card](../src/lib/components/admin/tools/ToolCard.svelte) — Internal to the administrator catalogue. It applies schema defaults and renders the controls and details supplied by callers.

# Read-only workspace listings

- [CatalogueCapabilities](../src/lib/components/dashboard/CatalogueCapabilities.svelte) — Dashboard composition for the user's visible capabilities. Keep access decisions and inventory loading outside shared presenters.
- [CatalogueToolCard](../src/lib/components/dashboard/CatalogueToolCard.svelte) — Read-only dashboard card with execution schemas and no administration controls.

# Neutral tool presentation

- [ToolCard](../src/lib/components/domains/tools/ToolCard.svelte) — Neutral tool identity and card layout; use for tool listings with feature-owned content and action slots, not actor-specific wrappers.
- [ToolDescription](../src/lib/components/domains/tools/ToolDescription.svelte) — Expandable tool description; use to keep long or multiline descriptions compact within tool cards.
- [ToolParameterDetails](../src/lib/components/domains/tools/ToolParameterDetails.svelte) — Input parameter and schema presentation; use to show a tool's accepted arguments consistently.
- [ToolOutputSchemaDetails](../src/lib/components/domains/tools/ToolOutputSchemaDetails.svelte) — Output schema disclosure; use to show a tool's declared result structure or missing declaration.
- [Parameter mapping](../src/lib/components/domains/tools/json-schema-tool-parameters.ts) — Map a tool's input schema to parameter rows for either actor.

# Catalogue patterns

- [CatalogControls](../src/lib/components/patterns/catalogues/CatalogControls.svelte) — Controlled search and page-size toolbar with optional filters; use for catalogues with caller-owned filtering and counts.
- [CapabilityCatalogGrid](../src/lib/components/patterns/catalogues/CapabilityCatalogGrid.svelte) — Responsive list grid; use to arrange capability cards consistently, supplying list items as content.
- [ScrollableToolCatalog](../src/lib/components/patterns/catalogues/ScrollableToolCatalog.svelte) — Height-bounded, labelled scroll region for tool lists; place catalogue controls and pagination outside it.
- [CatalogPagination](../src/lib/components/patterns/catalogues/CatalogPagination.svelte) — Controlled previous/next navigation with page count; use for paged catalogues while the parent owns navigation.
