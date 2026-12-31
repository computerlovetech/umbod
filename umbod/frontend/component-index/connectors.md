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
- [ConnectorStatusOverview](../src/lib/components/admin/connectors/ConnectorStatusOverview.svelte) — Icon-led status bar with an optional spotlight; use for caller-owned facts such as MCP discovery health or SDK runtime readiness.
- [ConnectorReferenceGroup](../src/lib/components/domains/connectors/ConnectorReferenceGroup.svelte) — Titled definition-list section; use with technical-detail rows inside the connector reference list.
- [ConnectorDetailItem](../src/lib/components/domains/connectors/ConnectorDetailItem.svelte) — Definition-list label/value row with indicator tones; use for connector summary or technical-detail properties.

# Identity and status

- [ConnectorIcon](../src/lib/components/domains/connectors/ConnectorIcon.svelte) — Decorative image or initials for connector and permission source rows; the caller provides the accessible name.
- [ConnectionStatusBadge](../src/lib/components/personal-connections/ConnectionStatusBadge.svelte) — Compact or full personal-access status; use for connection cards and connector selector metadata.

# Setup and publication

- [McpSetupReview](../src/lib/components/connector-setup/McpSetupReview.svelte) — Versioned shared MCP update review with public corrections, credential-loss consent and separate approval; generic creation opens the setup wizard.
- [AddConnector](../src/lib/components/admin/connectors/AddConnector.svelte) — Administrator setup picker for MCP servers and eligible SDK connectors, whether installed or submitted via MCP.
- [SetupFrame](../src/lib/components/connector-setup/SetupFrame.svelte) — Browser setup shell with status, retry and page lifecycle hooks for SDK reviews.
- [Connector setup fields](../src/lib/components/domains/connectors/setup/README.md) — Editable MCP and SDK fields without routing, credential collection or approval actions.
- [SdkSetupProposal](../src/lib/components/domains/connectors/sdk/SdkSetupProposal.svelte) — Read-only SDK setup identity and expandable revision details; callers own target review, settings and approval.
- [SdkSetupStatus](../src/lib/components/domains/connectors/sdk/SdkSetupStatus.svelte) — Nonsecret SDK setup progress and outcomes; compose caller-owned recovery actions without coupling to a route or API.
- [SdkConfigurationFields](../src/lib/components/domains/connectors/sdk/SdkConfigurationFields.svelte) — Controlled scalar and choice fields for SDK setup and administration; callers own draft values, errors and submission.
- [SdkHttpDestinationFields](../src/lib/components/domains/connectors/sdk/SdkHttpDestinationFields.svelte) — HTTPS origin and author-compatible authentication selection for SDK setup, editing and revision review.
- [SdkHttpTokenFields](../src/lib/components/domains/connectors/sdk/SdkHttpTokenFields.svelte) — Masked bearer, header and OAuth2 Basic credentials with token endpoint and scope fields for SDK setup, editing and revision review.

# Actor-owned workflows

- [Standalone connector reviews](../src/lib/components/standalone-setup/README.md) — Register REST-backed administrator reviews for both standalone hosts; keep MCP setup handoffs separate.

- [Personal OAuth review](../src/lib/components/personal-oauth-review/README.md) — Administrator creation and policy replacement in browser and trusted App hosts; keep one review state per host to prevent repeat decisions.

- [Deletion reviews](domain-components.md#administrator-deletion-reviews) — Shared workspace and standalone reviews, including SDK HTTP binding removal.
- [SdkConnectorConfiguration](../src/lib/components/admin/sdk-connectors/SdkConnectorConfiguration.svelte) — Administrator wizard with one review for all settings and authentication edits; use the shared fields for other workflows.

- [Personal MCP administration](../src/lib/components/admin/personal-mcp-servers/README.md) — Reviews tool revisions with shared cards, activation toggles and a save bar; connector access and tool grants belong to group permissions.
- [Permissions composition](../src/lib/components/admin/group-permissions/README.md) — Use the shared connector editor for group and replacement targets in Access; personal connector access stays separate.
- [SDK connector composition](../src/lib/components/admin/sdk-connectors/README.md) — Owns setup, connection tests, publication, capability activation, tool policies and revision review; reuse the shared controls, not this workflow.
