---
type: Software Module
title: "Frontend components"
description: "Reusable and actor-owned Svelte presentation and interaction modules."
---

# Reuse boundaries

- [Primitives](./primitives/README.md) — Buttons, selection, fields, disclosure and loading. Depend only on other primitives and shared styles.
- [Split workspace](./patterns/workspace/SplitWorkspace.svelte) — Shared sidebar and detail layout with mobile drawer navigation.
- [Catalogue patterns](./patterns/catalogues/README.md) — Layout, navigation and feedback built on primitives. Callers supply the items and actions.
- [Tools](./domains/tools/README.md) — Neutral tool identity, descriptions and schemas. Keep actor defaults and management controls out of the domain.
- [Connectors](./domains/connectors/README.md) — Connector identity and setup fields without workspace dependencies.
- [Administrator tool catalogue](./admin/tools/README.md) — Use the complete listing for each connector. The dashboard owns its separate read-only composition.

# Files

- [admin/](./admin/README.md) — Administration workspaces, permissions and shared controls.
- [Connector setup](./connector-setup/README.md) — Browser approval, publication and recovery for connector handoffs.
- [Standalone reviews](./standalone-setup/README.md) — App and browser hosts for connector setup and deletion reviews.
- [Deletion reviews](./deletion-review/README.md) — Group, namespace and connector decisions shared across the workspace, browser and trusted App.
- [Personal OAuth review](./personal-oauth-review/README.md) — Administrator review of proposed personal MCP settings in either standalone host.
- [Workspace frame](./workspace/README.md) — Route-group-owned sidebar, profile access and scoped page lifetimes.
- [Dashboard and Connectors](./dashboard/README.md) — Account-scoped Dashboard composition, catalogue workspace, and standalone design preview.
- [feedback/](./feedback/) — Toast presentation and state.
- [files](./files/README.md) — User filesystem workspace.
- [Getting started](./getting-started/README.md) — Harness installation and connection guidance.
- [Settings](./settings/README.md) — Personal token management and one-time telemetry configuration.
- [Identity observation](./identity-directory/README.md) — Root-mounted browser observation lifecycle.
- [header/](./header/) — Header and account presentation.
- [Dashboard reports](./agent-behaviour/README.md) — Account and role lifetime for agent-submitted findings.
- [personal-connections](./personal-connections/README.md) — Owner-scoped connection controls.
- [shared](./shared/README.md) — Actor-independent presentation.

# Architecture

- [ADR-007: Actor-Specific Composition](../../../../project/architecture-records/ADR-007-actor-specific-ui-composition.md) — Shared mechanics and actor-owned presentation boundaries.
- [Semantic theme](../styles/admin.css) — Palette derived from the website and documentation; retain intentional vendor logo colours.
