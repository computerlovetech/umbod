---
type: Software Module
title: Administration routes
description: Capability-checked administration layout, workspaces and compatibility redirects.
---

# Layout

- [Administration shell](./+layout.svelte) — Persistent navigation and account controls across administration sections.
- [Shell presentation](./admin-shell-presentation.ts) — Route-specific rail selection, content width and loading scope.
- [Administration authorization](./+layout.ts) — Authenticated profile loading and administration capability checks.
- [Layout tests](./layout.test.ts) — Capability denial, authenticated identity and preserved HTTP failures.
- [Administration entry](./+page.ts) — Redirect to the connector workspace.

# Workspaces

- [Insights and diagnostic patterns](./(agent-insights)/insights/README.md) — Behaviour findings, log analytics and the standalone pattern editor.
- [Portable connectors](./(connector-workspace)/portable-connectors/+page.svelte) — Configuration and Tools deep links, publication and activation for portable connectors in the shared inventory.
- [Access](./access/README.md) — Groups, shared namespaces, group permissions, and agent tokens.
- [System settings](./system-settings/+page.svelte) — Instance-wide settings; the filesystem approval section exists only when the filesystem is on.
- [System settings page test](./system-settings/page.test.ts) — Default section and section list with the filesystem on and off.

# Compatibility redirects

- [Agent behaviour](./agent-behaviour/README.md) — Legacy route redirecting to Insights findings.
- [Log analytics](./analytics/README.md) — Legacy route redirecting to Insights log analytics.
