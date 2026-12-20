---
type: Software Module
title: Dashboard activity
description: Role-scoped activity reads and dashboard interaction state.
---

# Files

- [Activity API port](domain/activity-api.ts) — Typed queries and reports for projection, collection and MCP resources.
- [Activity schemas](domain/activity-schemas.ts) — UTC windows, scoped filters, safe operation metadata, measurements and independent health and request contracts.
- [MCP usage](../../usage/usage-schemas.ts) — Validates consecutive UTC dates, outcome totals and tool rankings independently of dashboard presets.
- [HTTP adapter](infrastructure/activity-api.ts) — Validated personal and administrator GET requests and selection checks, including UTC dates touched by the exact MCP window.
- [Activity state](activity-state.svelte.ts) — Verified account lifetime, discovery, active view, cancellation and snapshot recovery.
- [Selection](selection.svelte.ts) — UTC presets, custom periods, harness scope and local drill-down filters.
- [Reports](reports.svelte.ts) — Shared snapshot, rankings, conversation timelines and operation navigation.
- [Panel](panel.svelte.ts) — Independent reads, retries, explicit continuation and complete daily series.
- [Dashboard account scope](../state/dashboard-activity-state.svelte.ts) — Account and role observation, suspension and revalidation.
- [Presentation](presentation.ts) — Safe detail labels, harness identity, durations and UTC timestamps.
- [Activity components](../../components/dashboard/activity/README.md) — Scoped reports, diagnostics and independent server requests.
