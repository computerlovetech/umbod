---
type: Software Module
title: SDK connector administration
description: Configuration, HTTP authentication, publication, tool invocation policy, revision upgrades, and deletion for installed and MCP-authored SDK connectors.
---

# Workspace

- [SDK connector workspace](./SdkConnectorWorkspace.svelte) — Shows capability tabs, runtime state and installed delivery status; offers deletion only for MCP-authored connectors.
- [Description editor selection](./sdk-capability-description-selection.svelte.ts) — Keeps the shared editor tied to the clicked row without changing the Tools deep link.
- [Workspace state](./sdk-connector-workspace-state.svelte.ts) — Coordinates selected connector state, local mutation interlocks, and in-place detail refresh.
- [Configuration wizard](./SdkConnectorConfiguration.svelte) — Collects settings and authentication edits for explicit confirmation, distinguishing rotations from irreversible removals.
- [Wizard state](./sdk-configuration-wizard-state.svelte.ts) — Coordinates settings and target review and refreshes the workspace after a confirmed save.
- [Binding save state](./binding-save-state.svelte.ts) — Holds a pending review in memory and reconciles uncertain decisions from an opaque browser marker.
- [Configuration state](./sdk-configuration-state.svelte.ts) — Owns typed drafts, offline diagnostics and live connection test feedback for the selected snapshot.
- [Target editors](./target-editors.ts) — Registered editors consume the configuration snapshot and collect target changes for one revision-guarded save.
- [HTTP authentication](./SdkConnectorHttpAuthentication.svelte) — Edits HTTPS origins and manages no-auth, bearer, and declared token headers with write-only rotation and removal.
- [Write-only token field](../../primitives/fields/WriteOnlyTokenField.svelte) — SDK selects fresh-token guidance when a target already has a stored token.
- [HTTP authentication state](./sdk-http-authentication-state.svelte.ts) — Stages version-guarded edits, whole-set token rotation and removal, clears secrets and adopts returned binding versions.
- [Tools inventory](./SdkConnectorTools.svelte) — Pinned tool declarations and a shared Save tools action for staged settings.
- [Tool settings draft](./sdk-tool-settings-draft.svelte.ts) — Stages eligible activation and revisioned Direct/Ask changes for one atomic save.
- [Read activation draft](./sdk-read-activations.svelte.ts) — Stages prompt, fixed resource and template activation by kind and original key.
- [Tools state](./sdk-tools-state.svelte.ts) — Loads, filters, and pages the selected connector inventory across capability-tab changes.
- [Runtime state](./sdk-runtime-state.svelte.ts) — Reads bounded runtime diagnostics and reconciles publication and batched tool writes in place.
- [Runtime feedback](./sdk-runtime-feedback.ts) — Maps known checks and eligibility failures to host-owned copy.
- [Workspace tests](./sdk-connector-workspace.dom.test.ts) — Tool inventory, runtime controls, revision review, reviewed deletion, and connector navigation.

# Revision review

- [Revision controls](./SdkConnectorRevisions.svelte) — Opens the review drawer and requests explicit approval of binding changes, authentication and permanent losses.
- [Revision comparison](./SdkConnectorRevisionReview.svelte) — Shows exact-pair capability and test changes, configuration retention and blockers inside the review drawer.
- [Revision targets](./revision-targets.ts) — Composes target-specific reviews and fresh replacements for the inspected pair.
- [HTTP revision draft](./http-revision-draft.ts) — Collects fresh inputs for configure actions only and clears secrets at the end of review.
- [HTTP dependency review](./SdkRevisionDependencies.svelte) — Shows operation changes, raw access, retained and removed destinations, and fresh connection forms.
- [Revision ID display](./SdkRevisionId.svelte) — Displays short identifiers with full values accessible.
- [Revision state](./sdk-revision-state.svelte.ts) — Checks origin-specific review eligibility, pinned evidence and stale or unconfirmed switches.
- [Revision feedback](./sdk-revision-feedback.ts) — Maps revision failures, configuration verdicts, and blocker codes to safe text.
- [Revision state tests](./sdk-revision-state.test.ts) — Covers obsolete responses, interlocks, receipt validation, stale state, and recovery.
