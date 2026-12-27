---
type: Software Module
title: "Group permissions components"
description: "Persistent group permissions workspace, tab editors and permission drafts."
---

# Files

- [group-permissions-components.test.ts](./group-permissions-components.test.ts) — Permission workspace presentation tests.
- [group-permissions-catalogue.dom.test.ts](./group-permissions-catalogue.dom.test.ts) — Mounted catalogue updates and named unavailable-grant removal, save and failure interactions.
- [group-permissions-loader.ts](./group-permissions-loader.ts) — Selected group grant snapshots, assignable targets and display-only connector inventory.
- [group-permissions-state.svelte.ts](./group-permissions-state.svelte.ts) — Drafts for connector grants and explicit SDK capability selections, eligibility and unavailable-grant projections.
- [group-permissions-state.test.ts](./group-permissions-state.test.ts) — Group selection, exact grant eligibility, metadata fallback and disposal fencing tests.
- [GroupPermissionsManager.svelte](./GroupPermissionsManager.svelte) — Expandable connector grants and permission save controls.
- [GroupExposureView.svelte](./GroupExposureView.svelte) — Group mode selection, defaults and overrides for built-in providers and connector tools.
- [group-exposure-state.svelte.ts](./group-exposure-state.svelte.ts) — Independent override drafts, connector batch saves and revision-checked built-in writes.
- [group-exposure.dom.test.ts](./group-exposure.dom.test.ts) — Mode eligibility, group switching, inheritance, policy preservation and partial saves.
- [ConnectorPermissionList.svelte](./ConnectorPermissionList.svelte) — Expandable grants with individual capability selection instead of connector access for managed SDK connectors.
- [ConnectorCapabilityPicker.svelte](./ConnectorCapabilityPicker.svelte) — Connector-wide selection and counted Tools, Prompts and Resources tabs.
- [CapabilityInventory.svelte](./CapabilityInventory.svelte) — Search, filtered bulk selection and individual grants for the current tab.
- [connector-capability-picker.svelte.ts](./connector-capability-picker.svelte.ts) — Category membership, selection summaries and search matching.
- [connector-capability-picker.dom.test.ts](./connector-capability-picker.dom.test.ts) — Scoped selection, resource templates and mixed-state checkbox interactions.
- [GroupPermissionsWorkspace.svelte](./GroupPermissionsWorkspace.svelte) — Persistent group sidebar, selected-group header and editor slot.
- [group-permissions-context.ts](./group-permissions-context.ts) — Layout-scoped workspace context.
- [group-permissions-route-state.svelte.ts](./group-permissions-route-state.svelte.ts) — URL-derived editor, requested group, and group navigation links.
- [group-permissions-workspace-state.svelte.ts](./group-permissions-workspace-state.svelte.ts) — Layout-owned permission state, lazy loading, shared selection and cross-tab discard guards.
- [skill-grant-sources.ts](./skill-grant-sources.ts) — Group published skills by source identity and summarize stored grants.
- [skill-grants-state.svelte.ts](./skill-grants-state.svelte.ts) — Cancellable skill catalogue and source metadata, group-instance-scoped writes, reconciliation, and disclosure.
- [SkillGrantsView.svelte](./SkillGrantsView.svelte) — Expandable skill source list with stored grant status and eligible grant or revoke controls.
- [skill-grants-state.test.ts](./skill-grants-state.test.ts) — Duplicate-write protection, fresh instance recovery, and cancellation tests.
- [skill-grants-view.dom.test.ts](./skill-grants-view.dom.test.ts) — Source disclosure, grant and revoke controls, authorization, and read retry behavior.
- [group-permissions-workspace-state.test.ts](./group-permissions-workspace-state.test.ts) — Lazy loading, draft retention, shared selection and disposal tests.
- [group-permissions-workspace.dom.test.ts](./group-permissions-workspace.dom.test.ts) — Stable chrome, editor replacement and save-after-unmount tests.
- [group-permissions-saver.ts](./group-permissions-saver.ts) — Atomic connector permission save port and validated browser adapter.
- [group-permissions-save.test.ts](./group-permissions-save.test.ts) — Connector save reconciliation, group replacement and missing identity tests.
- [workspace.test-support.ts](./workspace.test-support.ts) — In-memory workspace dependencies and request tracking.
- [WorkspaceTestHarness.test-support.svelte](./WorkspaceTestHarness.test-support.svelte) — Mounted tab-editor composition for lifecycle tests.
- [GroupPermissionsPage.svelte](./GroupPermissionsPage.svelte) — Shared page heading, tabs and editor spacing.
- [GroupPermissionsGroupHeader.svelte](./GroupPermissionsGroupHeader.svelte) — Shared selected-group identity and optional badge.
- [group-permissions-layout.test.ts](./group-permissions-layout.test.ts) — Shared page composition and group identity presentation tests.
- [GroupPermissionsGroupList.svelte](./GroupPermissionsGroupList.svelte) — Connector catalogue group selection, styling and accessibility.
- [group-permissions-group-list.dom.test.ts](./group-permissions-group-list.dom.test.ts) — Group selection callbacks and reactive presentation tests.
- [GroupPermissionsTabs.svelte](./GroupPermissionsTabs.svelte) — Group-aware connector, skills, filesystem and tool exposure links composed through shared subpage navigation.
- [shared/](./shared/) — Native dialog compatibility export.
- [Group management](../groups/README.md) — Central catalogue labels, descriptions and registration.
