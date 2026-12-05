---
type: Software Module
title: Administration Access routes
description: Administration sections for group management, shared namespaces, permissions, and agent tokens.
---

# Layout

- [+layout.svelte](./+layout.svelte) — Access-scoped Administration shell and URL-derived section navigation.
- [layout.test.ts](./layout.test.ts) — Canonical section links and current indicators.
- [filesystem-disabled.test.ts](./filesystem-disabled.test.ts) — Sections, permission tabs, not-found and redirect behaviour without the filesystem.

# Sections

- [+page.ts](./+page.ts) — Protected, validated group catalogue loader for the Groups index.
- [+page.svelte](./+page.svelte) — Groups workspace composition.
- [page.test.ts](./page.test.ts) — Group catalogue loading, authorization, and section presentation.
- [Shared namespaces](./namespaces/+page.svelte) — Administration inventory for creating, editing, and deleting shared namespaces.
- [Shared namespaces availability](./namespaces/+page.ts) — Answers the section with not found when the deployment has no filesystem.
- [Permissions](./permissions/README.md) — Persistent permission workspace and lazy editors.
- [Agent tokens view](./agent-tokens/+page.svelte) — Inventory for issuing, updating, and revoking agent tokens.
- [Agent tokens loader](./agent-tokens/+page.ts) — Protected token inventory and group catalogue loading.
