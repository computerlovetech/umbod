---
type: Software Module
title: MCP connector administration components
description: Shared and personal MCP workspaces, confirmation-owned mutations, and capability controls.
---

# Files

- [DownstreamMcpPageContent.svelte](./DownstreamMcpPageContent.svelte) — Page composition, registration, and mutation disposal.
- [DownstreamMcpWorkspace.svelte](./DownstreamMcpWorkspace.svelte) — Selection, publication, and reviewed deletion for shared and personal connectors.
- [downstream-mcp-workspace-state.svelte.ts](./downstream-mcp-workspace-state.svelte.ts) — Selects saved personal connectors in place and gates explicit publication on the current OAuth result.
- [downstream-mcp-workspace-state.test.ts](./downstream-mcp-workspace-state.test.ts) — Selection, mutation gates, and confirmation state tests.
- [downstream-mcp-mutation-state.svelte.ts](./downstream-mcp-mutation-state.svelte.ts) — Publication receipts, mutation locks, and selection refresh after a completed deletion review.
- [downstream-mcp-publication.dom.test.ts](./downstream-mcp-publication.dom.test.ts) — Shared and personal publication, deletion review decisions, retained filters, cancellation, competing actions and errors.
- [MCP controls acceptance tests](../../../acceptance/admin-downstream-mcp-connector-controls.test.ts) — Runtime actor/form presentation and validated-adapter behavior; retained catalogue and page lifecycle wiring checks.
- [MCP setup handoff](./mcp-handoff.ts) — Maps reviewed metadata and authentication suggestions into the wizard and rechecks configuration before submission.
- [McpEndpointSetupWizard.svelte](./McpEndpointSetupWizard.svelte) — Source selection, registry search, editable endpoint review, cancellation and explicit access check.
- [mcp-endpoint-setup-wizard.dom.test.ts](./mcp-endpoint-setup-wizard.dom.test.ts) — Handoff review and cancellation without probing, unverified access disclosure and continuation gating.
- [mcp-endpoint-setup-state.svelte.ts](./mcp-endpoint-setup-state.svelte.ts) — Wizard navigation, async search and check state, and setup-form handoff.
- [DownstreamMcpSetupModal.svelte](./DownstreamMcpSetupModal.svelte) — Shared connector creation and configuration.
- [Personal MCP administration](../personal-mcp-servers/README.md) — Personal registration, policy editing, pre-publication validation and group authorization guidance.
- [DownstreamMcpToolCatalog.svelte](./DownstreamMcpToolCatalog.svelte) — Supplies activation and invocation controls to the shared tool catalogue.
- [DownstreamMcpToolActivationToggle.svelte](./DownstreamMcpToolActivationToggle.svelte) — Tool activation control.
- [downstream-mcp-tool-catalog-state.svelte.ts](./downstream-mcp-tool-catalog-state.svelte.ts) — Tool activation and invocation-policy changes.
- [downstream-mcp-tool-catalog-state.test.ts](./downstream-mcp-tool-catalog-state.test.ts) — Tool catalogue mutation and reconciliation tests.
- [DownstreamMcpPromptCatalog.svelte](./DownstreamMcpPromptCatalog.svelte) — Prompt catalogue and activation controls.
- [downstream-mcp-prompt-catalog-state.svelte.ts](./downstream-mcp-prompt-catalog-state.svelte.ts) — Prompt activation changes and reconciliation.
- [downstream-mcp-prompt-catalog-state.test.ts](./downstream-mcp-prompt-catalog-state.test.ts) — Prompt mutation and reconciliation tests.
- [DownstreamMcpResourceCatalog.svelte](./DownstreamMcpResourceCatalog.svelte) — Resource catalogue and activation controls.
- [downstream-mcp-resource-catalog-state.svelte.ts](./downstream-mcp-resource-catalog-state.svelte.ts) — Resource activation changes and reconciliation.
