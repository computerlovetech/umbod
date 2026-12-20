---
type: Software Module
title: Group permissions routes
description: Persistent group selection, shared catalogue, and independent permission views under Access.
---

# Files

- [+layout.ts](./+layout.ts) — Shared catalogue loading and access error propagation.
- [+layout.svelte](./+layout.svelte) — Section-scoped workspace composition, selection reconciliation, activation, and disposal.
- [connectors/+page.svelte](./connectors/+page.svelte) — Connector detail consuming retained workspace state.
- [filesystem/+page.svelte](./filesystem/+page.svelte) — Filesystem detail consuming retained workspace state.
- [skills/+page.svelte](./skills/+page.svelte) — Last-approved skill metadata and stored grants for the workspace’s selected group.
- [tool-exposure/+page.svelte](./tool-exposure/+page.svelte) — Built-in and connector mode overrides for the selected group.
- [navigation.test.ts](./navigation.test.ts) — Protected catalogue loading and group navigation tests.
- [pages.test.ts](./pages.test.ts) — Shared layout presentation, encoded editor links, and selected group restoration.
- [Permissions components](../../../../lib/components/admin/group-permissions/README.md) — Shared workspace and editor state.
