---
type: Software Module
title: Frontend source
description: Workspace routes, shared UI, and feature state.
---

# Files

- [Routes](routes/README.md) — Pages and navigation.
- [Standalone documents](standalone/README.md) — Connector review and interactive MCP upload entrypoints.
- [Components](lib/components/README.md) — Shared UI.
- [Collection pages](lib/collection-page.ts) — Opt-in cursor queries and response validation for filesystem and administration lists.
- [Page test support](lib/collection-page.test-support.ts) — In-memory continuations for collection adapters.
- [Page contracts](lib/collection-page.test.ts) — Transport and validation checks for paged and complete reads.
- [SDK HTTP fields](lib/sdk-http.ts) — Shared validation for HTTPS origins, credential slots and token entry.
- [Administration](lib/admin/README.md) — Admin state and APIs.
- [Agent behaviour](lib/agent-behaviour/README.md) — Atomic definition editing and original diagnostic report snapshots.
- [Workspace](lib/workspace/README.md) — Workspace composition.
- [Dashboard](lib/dashboard/README.md) — Dashboard state.
- [Dashboard activity](lib/dashboard/activity/README.md) — Role-scoped activity API and Dashboard state.
- [Files](lib/files/README.md) — File browsing and uploads.
- [Personal connections](lib/personal-connections/README.md) — User connections.
- [Personal access tokens](lib/personal-access-tokens/README.md) — Validated owner-token management API.
- [Telemetry setup](lib/telemetry-setup/README.md) — Backend-configured telemetry onboarding availability and endpoint discovery.
- [Getting started](lib/components/getting-started/README.md) — OS-specific harness installation commands and personal telemetry setup.
- [Identity directory](lib/identity-directory/README.md) — Best-effort login observations and provider group suggestions.
- [Header](lib/header/README.md) — Header state.
- [Styles](app.css) — Global styling.
