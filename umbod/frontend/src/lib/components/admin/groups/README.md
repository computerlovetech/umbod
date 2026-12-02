---
type: Software Module
title: Group management
description: Central administration catalogue metadata forms and operation state.
---

# Files

- [GroupsManager.svelte](./GroupsManager.svelte) — Accessible catalogue, modal entry points and deletion confirmation.
- [GroupFormModal.svelte](./GroupFormModal.svelte) — Group creation and editing with manual Group ID entry.
- [GroupsWorkspace.svelte](./GroupsWorkspace.svelte) — Catalogue state ownership and disposal at the route data boundary.
- [groups-state.svelte.ts](./groups-state.svelte.ts) — In-place metadata reconciliation and revision recovery.
- [groups-state.test.ts](./groups-state.test.ts) — Operation state, identity and authorization tests.
- [groups-components.dom.test.ts](./groups-components.dom.test.ts) — Mounted form wiring and disposal tests.
