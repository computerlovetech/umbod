---
type: Component Reference
title: Domain components
description: Dashboard charts, agent reports, file previews, and feature composition references.
---

# Domain components

- [Component index](../COMPONENT_INDEX.md) — Browse the other component categories.

## Administrator deletion reviews

- [DeletionReview](../src/lib/components/deletion-review/DeletionReview.svelte) — Review deletion of connectors, groups, shared namespaces, skill sources or SDK HTTP bindings, or reset provider group mappings.
- [BindingConsequences](../src/lib/components/deletion-review/BindingConsequences.svelte) — Removal effects shared by the single-binding review and the SDK configuration wizard.
- [DeletionModal](../src/lib/components/deletion-review/DeletionModal.svelte) — Workspace dialog for connector, group, namespace or skill source deletion and provider mapping reset. Callers own selection and refresh.

## Dashboard visualizations

- [OutcomeRing](../src/lib/components/shared/dashboard/visualizations/OutcomeRing.svelte) — Tool-outcome ring and labelled counts from prepared projections; renders a neutral empty state, not an implied success rate.
- [OperationMixChart](../src/lib/components/shared/dashboard/visualizations/OperationMixChart.svelte) — Proportion bar with category labels, percentages and counts; caller supplies prepared operation totals and shares.
- [DailyActivityChart](../src/lib/components/shared/dashboard/visualizations/DailyActivityChart.svelte) — Stacked daily tool outcomes with hover/focus breakdowns and totals; caller supplies UTC labels and a positive axis maximum.
- [ToolRankingList](../src/lib/components/shared/dashboard/visualizations/ToolRankingList.svelte) — Ranked tool bars and counts with five static silhouettes when empty; caller owns sorting, filtering and limiting.

## Agent behaviour presentation

- [ReportsView](../src/lib/components/shared/agent-behaviour/ReportsView.svelte) — Diagnostic report filters and linked results with agent-reported triggers for personal and administrator views.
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

## Scope and composition

- [NamespacePermissions](../src/lib/components/admin/filesystem/NamespacePermissions.svelte) — Share namespace rows within Access; supply a group patch or recipient replacement editor for saves, reloads and optional activation controls.
- [Permissions editor](../src/lib/components/admin/group-permissions/README.md) — Share domain controls within Access. Keep selection, group patches and recipient replacements in the workspace.

- [SkillSourceIdentity](../src/lib/components/admin/skill-sources/SkillSourceIdentity.svelte) — GitHub icon, name, and repository reference for skill source rows.
- [SkillSourceRevision](../src/lib/components/admin/skill-sources/SkillSourceRevision.svelte) — GitHub provider and configuration revision for skill source rows.
- [Skill source administration](../src/lib/admin/skill-sources/README.md) — Owns source setup, configuration editing, deletion selection and standalone snapshot review; reuse the indexed dialog and controls.
- [Namespace administration composition](../src/lib/components/admin/filesystem/README.md) — Feature-owned namespace inventory and metadata dialogs; edit access separately in Permissions.
- [Agent behaviour composition](../src/lib/components/admin/agent-behaviour/README.md) — Feature-owned pattern editing, global reporting switch, and report inspection; reuse the indexed controls, not the administrator workflows.
- [Activity composition](../src/lib/components/dashboard/activity/README.md) — Scoped operation drill-downs, receipt diagnostics and separate MCP charts; reuse dashboard panels and neutral visualizations.
- [Dashboard composition](../src/lib/components/dashboard/README.md) — Feature-owned activity and connector pages plus a design preview; reuse the indexed presenters, not the page workflows.
- [Getting started composition](../src/lib/components/getting-started/README.md) — Desktop and browser installer flows, including their shared step navigation frame.
- [Account settings composition](../src/lib/components/settings/README.md) — Feature-owned profile and personal access navigation, token management, and telemetry setup.
- [Files compositions](../src/lib/components/files/README.md) — Feature-owned navigation, mutations and one five-permission sharing dialog for groups, users and managed recipients. Reuse controls, not workflows.
- [Component modules](../src/lib/components/README.md) — Browse all presentation modules; this index selects reusable building blocks rather than feature screens or actor-owned workflows.
- [Shared UI boundaries](../../project/architecture-records/ADR-007-actor-specific-ui-composition.md) — Use shared presentation for common mechanics; keep actor-specific policy and data loading in feature compositions.
