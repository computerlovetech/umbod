---
type: Software Module
title: Portable connector administration
description: Configuration, HTTP authentication, publication, tool invocation policy, revision upgrades, and deletion for submitted Portable connectors.
---

# Workspace

- [Portable connector workspace](./PortableConnectorWorkspace.svelte) — Shows capability tabs and runtime status. The row menu opens configuration, description, publication, and deletion dialogs.
- [Description editor selection](./portable-capability-description-selection.svelte.ts) — Keeps the shared editor tied to the clicked row without changing the Tools deep link.
- [Workspace state](./portable-connector-workspace-state.svelte.ts) — Coordinates selected connector state, local mutation interlocks, and in-place detail refresh.
- [Configuration wizard](./PortableConnectorConfiguration.svelte) — Shows applicable connector setup steps with one final Save action.
- [Wizard state](./portable-configuration-wizard-state.svelte.ts) — Plans steps, runs the connector's offline check before saving when supported, and submits settings and target changes atomically.
- [Configuration state](./portable-configuration-state.svelte.ts) — Owns draft values, read-only checks, and configuration writes for the selected connector.
- [Target editors](./target-editors.ts) — Registered editors consume the configuration snapshot and collect target changes for one revision-guarded save.
- [HTTP authentication](./PortableConnectorHttpAuthentication.svelte) — Edits HTTPS origins and manages no-auth, bearer, and declared token headers with write-only rotation and removal.
- [Write-only token field](../../primitives/fields/WriteOnlyTokenField.svelte) — Portable selects fresh-token guidance when a target already has a stored token.
- [HTTP authentication state](./portable-http-authentication-state.svelte.ts) — Stages version-guarded edits, whole-set token rotation and removal, clears secrets and adopts returned binding versions.
- [Tools inventory](./PortableConnectorTools.svelte) — Pinned tool declarations and a shared Save tools action for staged settings.
- [Tool settings draft](./portable-tool-settings-draft.svelte.ts) — Stages eligible activation and revisioned Direct/Ask changes for one atomic save.
- [Tools state](./portable-tools-state.svelte.ts) — Loads, filters, and pages the selected connector inventory across capability-tab changes.
- [Runtime state](./portable-runtime-state.svelte.ts) — Reads bounded runtime diagnostics and reconciles publication and batched tool writes in place.
- [Runtime feedback](./portable-runtime-feedback.ts) — Maps known checks and eligibility failures to host-owned copy.
- [Workspace tests](./portable-connector-workspace.dom.test.ts) — Tool inventory, runtime controls, revision review, confirmed deletion, and connector navigation.

# Revision review

- [Revision controls](./PortableConnectorRevisions.svelte) — Shows the live revision and opens the review drawer over the retained workspace. Restores focus on dismissal.
- [Revision comparison](./PortableConnectorRevisionReview.svelte) — Shows exact-pair tool changes, configuration retention, and blockers inside the review drawer.
- [Revision targets](./revision-targets.ts) — Composes target-specific reviews and fresh replacements for the inspected pair.
- [HTTP revision draft](./http-revision-draft.ts) — Collects fresh inputs for configure actions only and clears secrets at the end of review.
- [HTTP dependency review](./PortableRevisionDependencies.svelte) — Shows operation changes, raw access, retained and removed destinations, and fresh connection forms.
- [Revision ID display](./PortableRevisionId.svelte) — Displays short identifiers with full values accessible.
- [Revision state](./portable-revision-state.svelte.ts) — Owns the inspected pair, review-scoped target drafts, apply acknowledgment and recovery after stale or unconfirmed outcomes.
- [Revision feedback](./portable-revision-feedback.ts) — Maps revision failures, configuration verdicts, and blocker codes to safe text.
- [Revision state tests](./portable-revision-state.test.ts) — Covers obsolete responses, interlocks, receipt validation, stale state, and recovery.
