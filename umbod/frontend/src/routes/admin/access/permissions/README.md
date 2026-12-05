---
type: Software Module
title: Group permissions routes
description: Persistent group selection, shared catalogue, and independent permission editors under Access.
---

# Files

- [+layout.ts](./+layout.ts) — Shared catalogue loading and access error propagation.
- [+layout.svelte](./+layout.svelte) — Section-scoped workspace composition, selection reconciliation, activation, and disposal.
- [connectors/+page.svelte](./connectors/+page.svelte) — Connector detail consuming retained workspace state.
- [filesystem/+page.svelte](./filesystem/+page.svelte) — Filesystem detail consuming retained workspace state.
- [filesystem/+page.ts](./filesystem/+page.ts) — Redirects to the connectors editor, keeping the query, when the filesystem is off.
- [navigation.test.ts](./navigation.test.ts) — Protected catalogue loading and connector deep-link validation tests.
- [pages.test.ts](./pages.test.ts) — Shared layout presentation, encoded editor links, group restoration and the connectors-only layout.
- [Permissions components](../../../../lib/components/admin/group-permissions/README.md) — Shared workspace and editor state.
