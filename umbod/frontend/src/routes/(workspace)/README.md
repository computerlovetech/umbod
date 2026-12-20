---
type: Software Module
title: Workspace routes
description: Persistent user workspace layout and child routes with unchanged public URLs.
---

# Files

- [+layout.svelte](./+layout.svelte) — Persistent frame receiving root identity data and current pathname.
- [Workspace frame](../../lib/components/workspace/README.md) — Feature-owned shell, access scope and lifecycle regression tests.
- [Dashboard](./dashboard/+page.svelte) — Role-scoped harness and Umbod MCP activity at /dashboard.
- [Connectors](./connectors/+page.svelte) — Connector catalogue and personal authorization content at /connectors.
- [Files](./files/+page.svelte) — Filesystem content at /files.
- [Agent behaviour](./dashboard/agent-behaviour/+page.svelte) — Dashboard report list and URL-selected detail.
- [Report bookmarks](./admin/agent-behaviour/README.md) — Redirect-only routes for old report links.
- [Legacy activity redirect](./insights/activity/+page.ts) — Routes legacy activity bookmarks to Dashboard.
- [Getting started](./getting-started/README.md) — Harness onboarding under the retained workspace frame.
- [Account settings](./settings/README.md) — Read-only profile and personal access token management.
