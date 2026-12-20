---
type: Software Module
title: Agent behaviour
description: Validated configuration publication and self-reported diagnostic inspection.
---

# Files

- [API ports](api.ts) — Configuration, backend-owned defaults and report operations.
- [Schemas](domain/schemas.ts) — Validated wire contracts for the global reporting switch, playbook memberships and report history.
- [Editing rules](domain/editing.ts) — Plain-language configuration validation feedback.
- [Schema tests](domain/schemas.test.ts) — Unicode bounds, duplicate values and retained reference shapes.
- [HTTP adapters](infrastructure/api.ts) — Configuration and report routes over the shared transport.
- [Personal API](infrastructure/personal-api.ts) — Owner-only list and detail calls.
- [Report reads](infrastructure/report-reads-route.ts) — Shared validated list and matching report detail requests.
- [Adapter tests](infrastructure/api.test.ts) — Outbound validation, response parsing and report filters.
- [Configuration state](state/configuration-state.svelte.ts) — Pattern-first drafts, stable IDs, the global reporting draft and conflict-safe save.
- [Reports state](state/reports-state.svelte.ts) — Draft and applied queries, reusable findings lifecycle, original snapshots and confirmed deletion.
- [Page state](state/page-state.svelte.ts) — Owner-managed configuration lifetime, published filter options, access revocation and disposal.
- [Personal report state](state/personal-reports-state.svelte.ts) — Read-only report labels and access loss.
- [Admin report state](state/admin-reports-state.svelte.ts) — Confirmation, deletion and request cancellation.
- [State tests](state/agent-behaviour.test.ts) — Pattern editing, reporting defaults and switch behavior, limits, conflicts and asynchronous fences.
- [In-memory adapter](in-memory.test-support.ts) — Test-only API and deferred request support.
