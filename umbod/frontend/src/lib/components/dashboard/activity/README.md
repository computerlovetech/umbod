---
type: Software Module
title: Dashboard activity components
description: Dashboard views for observed operations, conversations, usage, collection health and independent MCP requests.
---

# Files

- [Activity](Activity.svelte) — Active dashboard view, selection summary and independent report composition.
- [ActivityControls](ActivityControls.svelte) — View navigation, applied UTC window, MCP attribution, date editor and report filters.
- [PeriodActions](PeriodActions.svelte) — Activity header controls for preset periods, custom date editing and refresh.
- [ActivityTotals](ActivityTotals.svelte) — Server counts, outcomes, execution failure rate and observed duration.
- [MeasureValue](MeasureValue.svelte) — Measured values, unavailable states and sample coverage.
- [UsageBreakdown](UsageBreakdown.svelte) — Token totals, included categories and pricing availability.
- [Rankings](Rankings.svelte) — Server groups, daily table and scoped drill-down actions.
- [Conversations](Conversations.svelte) — Search and chronological filtered timelines, replacing the source-specific session picker.
- [OperationList](OperationList.svelte) — Recent operations and conversation entries with evidenced parents.
- [OperationDetail](OperationDetail.svelte) — Safe metadata, usage and separately requested related events.
- [CollectionHealth](CollectionHealth.svelte) — Receipt-time counts, processing state and archive coverage.
- [McpUsageCharts](McpUsageCharts.svelte) — Independent server outcomes, operation mix, daily activity and tool rankings.
- [Detail dialog](detail-dialog.ts) — Native dialog lifecycle and scroll-preserving keyboard focus restoration.
- [PanelStatus](PanelStatus.svelte) — Loading, retry and explicit continuation controls.
- [Activity styles](activity.css) — Responsive layout and scoped controls for the activity views.
- [State and transport](../../../dashboard/activity/README.md) — Account-scoped selection, validated reads and query lifecycle.
