---
type: Software Module
title: Portable connector administration
description: Configuration, publication, and tool invocation policy for submitted portable connectors.
---

# Workspace

- [Portable connector workspace](./PortableConnectorWorkspace.svelte) — Shows capability tabs and runtime status. The row menu opens configuration, capability description, and publication dialogs.
- [Description editor selection](./portable-capability-description-selection.svelte.ts) — Keeps the shared editor tied to the clicked row without changing the Tools deep link.
- [Workspace state](./portable-connector-workspace-state.svelte.ts) — Owns selection-scoped state and URL-derived navigation.
- [Configuration editor](./PortableConnectorConfiguration.svelte) — Uses shared admin form fields for non-secret values and closes the dialog only after a confirmed save.
- [Configuration state](./portable-configuration-state.svelte.ts) — Owns draft values, read-only checks, and independent saves for the selected connector.
- [Tools inventory](./PortableConnectorTools.svelte) — Pinned tool declarations and a shared Save tools action for staged settings.
- [Tool settings draft](./portable-tool-settings-draft.svelte.ts) — Stages eligible activation and revisioned Direct/Ask changes for one atomic save.
- [Tools state](./portable-tools-state.svelte.ts) — Loads, filters, and pages the selected connector inventory across capability-tab changes.
- [Runtime state](./portable-runtime-state.svelte.ts) — Reads bounded runtime diagnostics and reconciles publication and batched tool writes in place.
- [Runtime feedback](./portable-runtime-feedback.ts) — Maps known checks and eligibility failures to host-owned copy.
- [Workspace tests](./portable-connector-workspace.dom.test.ts) — Tool inventory, runtime controls, error isolation, and connector navigation.
