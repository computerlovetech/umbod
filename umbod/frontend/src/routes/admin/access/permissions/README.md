---
type: Software Module
title: Permission target routes
description: Target selection, shared connector, Skills, filesystem and tool exposure permissions under Access.
---

# Files

- [+layout.ts](./+layout.ts) — Load recipient capabilities for the layout and compose available pickers.
- [load-permissions.ts](./load-permissions.ts) — Validate the selected route, redirect unsupported categories and read group data only for group administration.
- [+layout.svelte](./+layout.svelte) — Registered picker directories, account-scoped editor lifetime and dirty navigation guards.
- [connectors/+page.ts](./connectors/+page.ts) — Apply the shared selection and category checks before loading connector permissions.
- [connectors/+page.svelte](./connectors/+page.svelte) — Connector detail consuming retained workspace state.
- [filesystem/+page.ts](./filesystem/+page.ts) — Apply the shared selection and category checks before loading shared namespace access.
- [filesystem/+page.svelte](./filesystem/+page.svelte) — Shared namespace editor for the selected group or managed target.
- [skills/+page.ts](./skills/+page.ts) — Apply the shared selection and category checks before loading Skills assignments.
- [skills/+page.svelte](./skills/+page.svelte) — Last-approved skills and assignments for the active permission target.
- [tool-exposure/+page.ts](./tool-exposure/+page.ts) — Apply the shared selection and category checks before loading tool exposure.
- [tool-exposure/+page.svelte](./tool-exposure/+page.svelte) — Shared provider modes and effective tool routes for the selected permission target.
- [navigation.test.ts](./navigation.test.ts) — Protected catalogue loading, exact user links, picker eligibility and navigation guards.
- [pages.test.ts](./pages.test.ts) — Shared layout presentation, encoded editor links, and selected group restoration.
- [Permissions components](../../../../lib/components/admin/group-permissions/README.md) — Shared workspace and editor state.
