---
type: Software Module
title: "Permission target components"
description: "Target selection, shared connector, Skills, filesystem and tool exposure editors."
---

# Files

- [connector-editor.svelte.ts](./connector-editor.svelte.ts) — Shared exact grant draft, source labels, effective counts, bulk edits, discard and save guards.
- [target-pickers.ts](./target-pickers.ts) — Join policy to group registrations, agents and observed users for selection and navigation.
- [permission-presentation.ts](./permission-presentation.ts) — Target initials and save feedback shared by connector and Skills controls.
- [permission-workspace.svelte.ts](./permission-workspace.svelte.ts) — Own committed selection and editor lifetime by route, group instance and account. Sidebar choices request navigation only.
- [managed-selection.svelte.ts](./managed-selection.svelte.ts) — Resolve list or exact selections before activating the eligible editor.
- [directory-search.svelte.ts](./directory-search.svelte.ts) — Keep bounded search results independent of selection and discard obsolete responses.
- [group-namespaces.svelte.ts](./group-namespaces.svelte.ts) — Stage access by registration, acknowledge individual saves and guard unsaved changes during reload.
- [group-namespaces.test.ts](./group-namespaces.test.ts) — Partial saves, revision conflicts and recovery for group access changes.
- [managed-namespaces.svelte.ts](./managed-namespaces.svelte.ts) — Stage Filesystem activation, file and folder shares and direct namespace access together; preview inherited access and replace by etag.
- [managed-connectors.svelte.ts](./managed-connectors.svelte.ts) — Shared connector eligibility, exact inherited evidence and revision-checked managed replacements.
- [skill-grant-adapters.ts](./skill-grant-adapters.ts) — Translate group patches and replacement drafts, preserving direct skills outside the current catalogue.
- [PermissionsLayoutHarness.test-support.svelte](./PermissionsLayoutHarness.test-support.svelte) — Mount the Permissions layout with its real connector, Skills, filesystem and tool exposure pages.
- [permission-catalogue.test-support.ts](./permission-catalogue.test-support.ts) — Catalogue fixtures and picker selection for gated and ungated recipient tests.
- [permission-boundaries.test.ts](./permission-boundaries.test.ts) — Guard shared editors, routes and target clients against identity directories and kind dispatch.
- [permission-workspace.dom.test.ts](./permission-workspace.dom.test.ts) — Navigation, profile search and exact links, stale responses, server-owned editing and direct replacements.
- [managed-selection.dom.test.ts](./managed-selection.dom.test.ts) — Test-only third picker and directory using all four shared editors.
- [agent-permissions.dom.test.ts](./agent-permissions.dom.test.ts) — Overlap, bulk selection, conflicts and unavailable or obsolete agent snapshots.

- [group-permissions-components.test.ts](./group-permissions-components.test.ts) — Permission workspace presentation tests.
- [group-permissions-catalogue.dom.test.ts](./group-permissions-catalogue.dom.test.ts) — Mounted connector presentation, named unavailable-grant removal, save and failure interactions.
- [group-permissions-loader.ts](./group-permissions-loader.ts) — Load assignable targets and share downstream inventory across connector presentation and personal status within one load.
- [group-permissions-state.svelte.ts](./group-permissions-state.svelte.ts) — Load one group’s connector grants, patch the selected instance and refresh committed assignments.
- [group-editor.test-support.ts](./group-editor.test-support.ts) — Seed group detail and assignable targets through the normal editor read path.
- [group-permissions-state.test.ts](./group-permissions-state.test.ts) — Grant eligibility, unavailable-grant safeguards, metadata fallback and disposal fencing tests.
- [GroupPermissionsManager.svelte](./GroupPermissionsManager.svelte) — Expandable connector grants and permission save controls.
- [GroupExposureView.svelte](./GroupExposureView.svelte) — Shared provider choices, staged overrides, saved tool routes and group-only built-in settings.
- [exposure-editor.svelte.ts](./exposure-editor.svelte.ts) — Shared mode options, draft changes, selection validation and reset actions.
- [managed-exposure.svelte.ts](./managed-exposure.svelte.ts) — Target gate, saved routing evidence, etag-checked replacement and explicit reload after failure.
- [group-exposure-state.svelte.ts](./group-exposure-state.svelte.ts) — Combine scoped overrides with connector defaults and save connector batches separately from built-in overrides.
- [group-exposure.dom.test.ts](./group-exposure.dom.test.ts) — Mode eligibility, group switching, inheritance, policy preservation and partial saves.
- [ConnectorPermissionList.svelte](./ConnectorPermissionList.svelte) — Expandable grants with individual capability selection instead of connector access for managed SDK connectors.
- [ConnectorCapabilityPicker.svelte](./ConnectorCapabilityPicker.svelte) — Connector-wide selection and counted Tools, Prompts and Resources tabs.
- [CapabilityInventory.svelte](./CapabilityInventory.svelte) — Search, filtered bulk selection and individual grants for the current tab.
- [connector-capability-picker.svelte.ts](./connector-capability-picker.svelte.ts) — Category membership, selection summaries and search matching.
- [connector-capability-picker.dom.test.ts](./connector-capability-picker.dom.test.ts) — Scoped selection, resource templates and mixed-state checkbox interactions.
- [GroupPermissionsWorkspace.svelte](./GroupPermissionsWorkspace.svelte) — Use the layout workspace context for picker links, target selection, directory status and the shared editor slot.
- [group-permissions-context.ts](./group-permissions-context.ts) — Layout-scoped workspace context.
- [group-permissions-route-state.svelte.ts](./group-permissions-route-state.svelte.ts) — URL-derived target, editor links and draft navigation guards.
- [group-permissions-workspace-state.svelte.ts](./group-permissions-workspace-state.svelte.ts) — Activate and dispose the committed group editor, including connector dependencies for exposure and namespace departure guards.
- [skill-grant-sources.ts](./skill-grant-sources.ts) — Group published skills by source identity and summarize stored grants.
- [skill-grants-state.svelte.ts](./skill-grants-state.svelte.ts) — Shared direct and opt-in draft, effective preview, cancellable catalogue, disclosure and conflict recovery.
- [SkillGrantsView.svelte](./SkillGrantsView.svelte) — Expandable source catalogue, gate, direct and inherited access, effective status and eligible save controls.
- [skill-grants-state.test.ts](./skill-grants-state.test.ts) — Duplicate-write protection, fresh instance recovery, and cancellation tests.
- [skill-grants-view.dom.test.ts](./skill-grants-view.dom.test.ts) — Source disclosure, grant and revoke controls, authorization, and read retry behavior.
- [group-permissions-workspace-state.test.ts](./group-permissions-workspace-state.test.ts) — Namespace operation guards, account replacement and disposal tests.
- [group-permissions-workspace.dom.test.ts](./group-permissions-workspace.dom.test.ts) — Stable chrome, guarded draft disposal, independent namespace access, catalogue updates and stale account or save refresh fencing.
- [group-permissions-save.test.ts](./group-permissions-save.test.ts) — Connector save reconciliation, group replacement and missing identity tests.
- [workspace.test-support.ts](./workspace.test-support.ts) — Mounted group layout dependencies, navigation and request tracking.
- [WorkspaceTestHarness.test-support.svelte](./WorkspaceTestHarness.test-support.svelte) — Administration shell around the real permissions layout for chrome and sidebar tests.
- [GroupPermissionsPage.svelte](./GroupPermissionsPage.svelte) — Shared page heading, eligible category links preserving the selected identity and editor spacing.
- [GroupPermissionsGroupHeader.svelte](./GroupPermissionsGroupHeader.svelte) — Shared selected-group identity and optional badge.
- [group-permissions-layout.test.ts](./group-permissions-layout.test.ts) — Shared page composition and group identity presentation tests.
- [GroupPermissionsGroupList.svelte](./GroupPermissionsGroupList.svelte) — Permission target entries and accessible selection.
- [group-permissions-group-list.dom.test.ts](./group-permissions-group-list.dom.test.ts) — Group selection callbacks and reactive presentation tests.
- [shared/](./shared/) — Native dialog compatibility export.
- [Group management](../groups/README.md) — Central catalogue labels, descriptions and registration.
