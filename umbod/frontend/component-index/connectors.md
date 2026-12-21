---
type: Component Index
title: Connectors
description: Entry points for connector workspaces, setup fields, status and capability listings.
---

# Administrator workspace

- [ConnectorWorkspaceFrame](../src/lib/components/admin/connectors/ConnectorWorkspaceFrame.svelte) — Persistent split workspace for mixed admin connector inventory; shows actions on the selected row only, with actions supplied by the owning route.
- [ConnectorSidebarList](../src/lib/components/domains/connectors/ConnectorSidebarList.svelte) — Controlled connector rows with stable icons; use to combine local selection and peer navigation in one sidebar.
- [ConnectorListEmptyState](../src/lib/components/admin/connectors/ConnectorListEmptyState.svelte) — Centred, accessible placeholder icon for an empty connector inventory.
- [ConnectorDetailSummary](../src/lib/components/domains/connectors/ConnectorDetailSummary.svelte) — Connector header with focusable heading and optional technical-details disclosure; compose the reference list with connector-owned groups.
- [ConnectorCapabilities](../src/lib/components/admin/connectors/ConnectorCapabilities.svelte) — Tools, Prompts, and Resources navigation with counts; use shallow URL links for live views or local keyboard tabs for isolated comparisons.
- [Tool listings](tools.md) — Use the complete administrator catalogue for the Tools tab. Keep connector-specific loading and mutations in the caller.
- [ConnectorStatusOverview](../src/lib/components/admin/connectors/ConnectorStatusOverview.svelte) — Icon-led status bar with an optional spotlight; use for caller-owned facts such as MCP discovery health or Portable runtime readiness.
- [ConnectorReferenceGroup](../src/lib/components/domains/connectors/ConnectorReferenceGroup.svelte) — Titled definition-list section; use with technical-detail rows inside the connector reference list.
- [ConnectorDetailItem](../src/lib/components/domains/connectors/ConnectorDetailItem.svelte) — Definition-list label/value row with indicator tones; use for connector summary or technical-detail properties.

# Identity and status

- [ConnectorIcon](../src/lib/components/domains/connectors/ConnectorIcon.svelte) — Decorative image or initials for connector and permission source rows; the caller provides the accessible name.
- [ConnectionStatusBadge](../src/lib/components/personal-connections/ConnectionStatusBadge.svelte) — Compact or full personal-access status; use for connection cards and connector selector metadata.

# Setup and publication

- [McpSetupReview](../src/lib/components/connector-setup/McpSetupReview.svelte) — Versioned shared MCP update review with public corrections, credential-loss consent and separate approval; generic creation opens the setup wizard.

- [ConnectorConfigurationForm](../src/lib/components/admin/connectors/ConnectorConfigurationForm.svelte) — Native configuration review, optional checks and revision-aware saves with write-only credential fields.

- [AddConnector](../src/lib/components/admin/connectors/AddConnector.svelte) — Native, MCP, and Portable setup picker; opens pending MCP endpoint reviews by ID and lists only unconfigured Portable submissions.
- [SetupFrame](../src/lib/components/connector-setup/SetupFrame.svelte) — Browser setup shell with status, retry and page lifecycle hooks for native and Portable reviews.
- [Connector setup fields](../src/lib/components/domains/connectors/setup/README.md) — Editable native, MCP and Portable fields without routing, credential collection or approval actions.
- [PortableSetupProposal](../src/lib/components/domains/connectors/portable/PortableSetupProposal.svelte) — Read-only Portable setup identity and expandable revision details; callers own target review, settings and approval.
- [PortableSetupStatus](../src/lib/components/domains/connectors/portable/PortableSetupStatus.svelte) — Nonsecret native and Portable setup progress and outcomes; compose caller-owned recovery actions without coupling to a route or API.
- [PortableConfigurationFields](../src/lib/components/domains/connectors/portable/PortableConfigurationFields.svelte) — Controlled Portable runtime text and choice fields for setup and administration; callers supply draft values, errors and submission.
- [PortableHttpDestinationFields](../src/lib/components/domains/connectors/portable/PortableHttpDestinationFields.svelte) — HTTPS origin and author-compatible authentication selection for Portable setup, editing and revision review.
- [PortableHttpTokenFields](../src/lib/components/domains/connectors/portable/PortableHttpTokenFields.svelte) — Masked bearer, header and OAuth2 Basic credentials with token endpoint and scope fields for Portable setup, editing and revision review.

# Actor-owned workflows

- [Standalone connector reviews](../src/lib/components/standalone-setup/README.md) — Register REST-backed administrator reviews for both standalone hosts; keep legacy MCP setup actions separate.

- [Personal OAuth review](../src/lib/components/personal-oauth-review/README.md) — Administrator creation and policy replacement in browser and trusted App hosts; keep one review state per host to prevent repeat decisions.

- [DeletionReview](../src/lib/components/deletion-review/DeletionReview.svelte) — Administrator review of connector identity, effects and a single decision for authenticated browser, workspace and trusted App entrypoints.
- [ConnectorDeletionModal](../src/lib/components/admin/connectors/ConnectorDeletionModal.svelte) — Prepare an in-place deletion review for a raw MCP or Portable connector ID. The workspace owns selection and refresh after verified deletion.

- [Personal MCP administration](../src/lib/components/admin/personal-mcp-servers/README.md) — Reviews tool revisions with shared cards, activation toggles and a save bar; connector access and tool grants belong to group permissions.
- [Group permissions composition](../src/lib/components/admin/group-permissions/README.md) — One group selection across permission types; personal connector access and tool permissions are independent.
- [Portable connector composition](../src/lib/components/admin/portable-connectors/README.md) — Owns the Portable setup wizard, publication, tool settings, revision upgrades, and deletion; reuse the shared controls, not this workflow.
