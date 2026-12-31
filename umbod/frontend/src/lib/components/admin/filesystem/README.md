---
type: Software Module
title: "Shared namespace management"
description: "Shared namespace administration, group access and managed target permission controls."
---

# Files

- [AddNamespaceButton.svelte](./AddNamespaceButton.svelte) — Feature-owned header action opening namespace creation with pending-state protection.

- [NamespaceManagement.svelte](./NamespaceManagement.svelte) — Namespace inventory and record actions, including creation, editing and shared deletion review.
- [NamespacePermissions.svelte](./NamespacePermissions.svelte) — Group and managed namespace grants, effective access, and Filesystem activation warnings for ownership, deletion and group sharing.
- [namespace-access.ts](./namespace-access.ts) — Shared namespace rows, access labels and level validation for group patches and recipient replacements.
- [NamespaceFormModal.svelte](./NamespaceFormModal.svelte) — Feature-local name and optional description dialog, independent of group access assignment.
- [namespace-management-state.svelte.ts](./namespace-management-state.svelte.ts) — Metadata drafts, revision conflicts, deletion review refresh and protection against obsolete responses.
- [namespace-management-state.test.ts](./namespace-management-state.test.ts) — Draft/save, partial failure, metadata isolation, revision conflicts, reload decisions and obsolete-response tests.
- [namespace-management.dom.test.ts](./namespace-management.dom.test.ts) — Description modal, escaped list text, independent access, dismissal guards and conflict-recovery interactions.
- [NamespaceWorkspaceTestHarness.test-support.svelte](./NamespaceWorkspaceTestHarness.test-support.svelte) — Standalone namespace management and permission editor composition for interaction tests.

- [Group permissions workspace](../group-permissions/README.md) — Route-owned group selection, namespace drafts and sidebar interactions.
