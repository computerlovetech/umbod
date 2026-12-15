---
type: Component Reference
title: Domain components
description: Dashboard charts, insights, file previews, connector and tool presentation, and feature composition references.
---

# Domain components

- [Component index](../COMPONENT_INDEX.md) — Browse the other component categories.

## Dashboard visualizations

- [OutcomeRing](../src/lib/components/shared/dashboard/visualizations/OutcomeRing.svelte) — Tool-outcome ring and labelled counts from prepared projections; renders a neutral empty state, not an implied success rate.
- [OperationMixChart](../src/lib/components/shared/dashboard/visualizations/OperationMixChart.svelte) — Proportion bar with category labels, percentages and counts; caller supplies prepared operation totals and shares.
- [DailyActivityChart](../src/lib/components/shared/dashboard/visualizations/DailyActivityChart.svelte) — Stacked daily tool outcomes with hover/focus breakdowns and totals; caller supplies UTC labels and a positive axis maximum.
- [ToolRankingList](../src/lib/components/shared/dashboard/visualizations/ToolRankingList.svelte) — Ranked tool bars and counts with five static silhouettes when empty; caller owns sorting, filtering and limiting.

## Activity and Insights presentation

- [HarnessMetrics](../src/lib/components/personal/activity/HarnessMetrics.svelte) — Reuses the outcomes ring and ranking list for harness summaries and session details, alongside skill counts.
- [HarnessSessionPicker](../src/lib/components/personal/activity/HarnessSessionPicker.svelte) — Controlled newest-first horizontal session cards with keyboard navigation; callers own disclosure, search, results, selection, and pagination.

- [AnalyticsWorkspace](../src/lib/components/shared/analytics/AnalyticsWorkspace.svelte) — Log queries, aggregate results, and session drill-down; callers inject state with the correct data scope.
- [ReportsView](../src/lib/components/shared/agent-behaviour/ReportsView.svelte) — Diagnostic report filters and linked results with agent-reported triggers for personal and admin Insights.
- [ReportDetailView](../src/lib/components/shared/agent-behaviour/ReportDetailView.svelte) — Diagnostic report with saved evidence, criteria, and agent-reported trigger; callers provide read state and actions.

## Files presentation

- [CsvPreview](../src/lib/components/files/preview/CsvPreview.svelte) — Content-only comma-separated table; shows up to 200 rows and 50 columns without header guessing, with plain text fallback for malformed CSV.
- [TextPreview](../src/lib/components/files/preview/TextPreview.svelte) — Content-only read-only plain text; preserves whitespace, wraps long lines and never interprets HTML or Markdown.
- [ImagePreview](../src/lib/components/files/preview/ImagePreview.svelte) — Content-only responsive raster image; use with a prepared image data URL and an optional decode-failure callback.
- [PdfPreview](../src/lib/components/files/preview/PdfPreview.svelte) — Content-only PDF frame; use with a prepared PDF data URL and a browser with built-in PDF viewing.
- [MarkdownPreview](../src/lib/components/files/preview/MarkdownPreview.svelte) — Content-only Markdown with highlighted code and bounded Mermaid diagrams; hides front matter, escapes HTML, omits images and restricts links.
- [PermissionBadge](../src/lib/components/files/PermissionBadge.svelte) — Compact caller-permission summary for file and folder rows; accepts permissions only, without ownership or operation eligibility.
- [FileTypeIcon](../src/lib/components/files/FileTypeIcon.svelte) — Accessible file-format, folder and explicit home SVGs; groups MIME types and extensions without loading file contents.
- [NamespaceIcon](../src/lib/components/admin/filesystem/NamespaceIcon.svelte) — Decorative folder tile for shared namespace rows with a visible name.

## Connector and catalogue presentation

- [AddConnector](../src/lib/components/admin/connectors/AddConnector.svelte) — Native, MCP, and Portable setup picker; opens pending MCP endpoint reviews by ID and lists only unconfigured Portable submissions.
- [Connector setup fields](../src/lib/components/shared/connector-setup/README.md) — Editable native, MCP and Portable fields without routing, credential collection or approval actions.
- [SetupFrame](../src/lib/components/connector-setup/SetupFrame.svelte) — Browser setup shell with status, retry and page lifecycle hooks for native and Portable reviews.
- [HttpSetupProposal](../src/lib/components/shared/portable-connectors/HttpSetupProposal.svelte) — Read-only Portable setup identity and expandable revision details; callers own target review, settings and approval.
- [HttpSetupStatus](../src/lib/components/shared/portable-connectors/HttpSetupStatus.svelte) — Nonsecret native and Portable setup progress and outcomes; compose caller-owned recovery actions without coupling to a route or API.
- [ConnectorIcon](../src/lib/components/admin/connectors/ConnectorIcon.svelte) — Decorative image or initials for connector and permission source rows; the caller provides the accessible name.
- [ConnectorSidebarList](../src/lib/components/admin/connectors/ConnectorSidebarList.svelte) — Controlled connector rows with stable icons; use to combine local selection and peer navigation in one sidebar.
- [ConnectorWorkspaceFrame](../src/lib/components/admin/connectors/ConnectorWorkspaceFrame.svelte) — Persistent split workspace for mixed admin connector inventory; shows actions on the selected row only, with actions supplied by the owning route.
- [ConnectorDetailSummary](../src/lib/components/admin/connectors/ConnectorDetailSummary.svelte) — Connector header with focusable heading and optional technical-details disclosure; compose the reference list with connector-owned groups.
- [ConnectorCapabilities](../src/lib/components/admin/connectors/ConnectorCapabilities.svelte) — Tools, Prompts, and Resources navigation with counts; use shallow URL links for live views or local keyboard tabs for isolated comparisons.
- [PersonalServerPolicyPanel](../src/lib/components/admin/personal-mcp-servers/PersonalServerPolicyPanel.svelte) — Admin-only OAuth configuration and check state alongside private user responsibilities.
- [ConnectorStatusOverview](../src/lib/components/admin/connectors/ConnectorStatusOverview.svelte) — Icon-led status bar with an optional spotlight; use for caller-owned facts such as MCP discovery health or Portable runtime readiness.
- [ConnectorReferenceGroup](../src/lib/components/admin/connectors/ConnectorReferenceGroup.svelte) — Titled definition-list section; use with technical-detail rows inside the connector reference list.
- [ConnectorDetailItem](../src/lib/components/admin/connectors/ConnectorDetailItem.svelte) — Definition-list label/value row with indicator tones; use for connector summary or technical-detail properties.
- [ConnectorListEmptyState](../src/lib/components/admin/connectors/ConnectorListEmptyState.svelte) — Centred, accessible placeholder icon for an empty connector inventory.
- [AdminPublicationStatus](../src/lib/components/admin/shared/AdminPublicationStatus.svelte) — Publication-status pill; use for published, draft, or unconfigured states, not as a general-purpose badge.
- [CatalogControls](../src/lib/components/admin/shared/CatalogControls.svelte) — Controlled search and page-size toolbar with optional filters; use for catalogues with caller-owned filtering and counts.
- [ScrollableToolCatalog](../src/lib/components/admin/shared/ScrollableToolCatalog.svelte) — Height-bounded, labelled scroll region for tool lists; place catalogue controls and pagination outside it.
- [CatalogPagination](../src/lib/components/admin/shared/CatalogPagination.svelte) — Controlled previous/next navigation with page count; use for paged catalogues while the parent owns navigation.
- [ToolSaveBar](../src/lib/components/admin/connectors/ToolSaveBar.svelte) — Dirty/pending save-status strip with action content; use for unsaved tool, prompt, or resource catalogue changes.
- [InvocationPolicyControl](../src/lib/components/admin/connectors/InvocationPolicyControl.svelte) — Direct/approval policy selector with conflict feedback; use for administrator-managed connector invocation policies.
- [ConnectionStatusBadge](../src/lib/components/personal-connections/ConnectionStatusBadge.svelte) — Compact or full personal-access status; use for connection cards and connector selector metadata.

## Tool presentation

- [ToolCard](../src/lib/components/shared/tools/ToolCard.svelte) — Neutral tool identity and card layout; use for tool listings with feature-owned content and action slots, not actor-specific wrappers.
- [ToolDescription](../src/lib/components/shared/tools/ToolDescription.svelte) — Expandable tool description; use to keep long or multiline descriptions compact within tool cards.
- [ToolParameterDetails](../src/lib/components/shared/tools/ToolParameterDetails.svelte) — Input parameter and schema presentation; use to show a tool's accepted arguments consistently.
- [ToolOutputSchemaDetails](../src/lib/components/shared/tools/ToolOutputSchemaDetails.svelte) — Output schema disclosure; use to show a tool's declared result structure or missing declaration.

## Scope and composition

- [SkillSourceIdentity](../src/lib/components/admin/skill-sources/SkillSourceIdentity.svelte) — GitHub icon, name, and repository reference for skill source rows.
- [SkillSourceRevision](../src/lib/components/admin/skill-sources/SkillSourceRevision.svelte) — GitHub provider and configuration revision for skill source rows.
- [Skill source administration](../src/lib/admin/skill-sources/README.md) — Owns source setup, configuration editing, and standalone snapshot review; reuse the indexed dialog and controls.
- [Namespace administration composition](../src/lib/components/admin/filesystem/README.md) — Feature-owned namespace inventory, metadata dialogs, and a separate group access editor; reuse the indexed controls, not the workflows.
- [Group permissions composition](../src/lib/components/admin/group-permissions/README.md) — One group selection across permission types; each domain owns its grant view and rules.
- [Agent behaviour composition](../src/lib/components/admin/agent-behaviour/README.md) — Feature-owned pattern editing, global reporting switch, and report inspection; reuse the indexed controls, not the administrator workflows.
- [Dashboard composition](../src/lib/components/dashboard/README.md) — Feature-owned personal activity and connector pages plus a design preview; reuse the indexed presenters, not the page workflows.
- [Getting started composition](../src/lib/components/getting-started/README.md) — Desktop and browser installer flows, including their shared step navigation frame.
- [Account settings composition](../src/lib/components/settings/README.md) — Feature-owned profile and personal access navigation, token management, and telemetry setup.
- [Files compositions](../src/lib/components/files/README.md) — Feature-owned Locations navigation, details, sharing and mutation workflows; reuse neutral layouts and controls, not these compositions.
- [Portable connector composition](../src/lib/components/admin/portable-connectors/README.md) — Owns the Portable setup wizard, publication, tool settings, revision upgrades, and deletion; reuse the shared controls, not this workflow.
- [Component modules](../src/lib/components/README.md) — Browse all presentation modules; this index selects reusable building blocks rather than feature screens or actor-owned workflows.
- [Shared UI boundaries](../../project/architecture-records/ADR-007-actor-specific-ui-composition.md) — Use shared presentation for common mechanics; keep actor-specific policy and data loading in feature compositions.
