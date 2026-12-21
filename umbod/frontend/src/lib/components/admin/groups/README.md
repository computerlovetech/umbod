---
type: Software Module
title: Group management
description: Central administration catalogue metadata forms and operation state.
---

# Files

- [GroupsManager.svelte](./GroupsManager.svelte) — Accessible catalogue, metadata forms and in-place deletion reviews.
- [GroupFormModal.svelte](./GroupFormModal.svelte) — Group creation and editing with manual Group ID entry.
- [GroupsWorkspace.svelte](./GroupsWorkspace.svelte) — Catalogue state ownership and disposal at the route data boundary.
- [groups-state.svelte.ts](./groups-state.svelte.ts) — Metadata revision recovery and receipt-driven catalogue refresh.
- [groups-state.test.ts](./groups-state.test.ts) — Operation state, identity and authorization tests.
- [groups-components.dom.test.ts](./groups-components.dom.test.ts) — Mounted form wiring, deletion cancellation, refresh failure and disposal tests.
