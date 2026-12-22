---
type: Software Module
title: Administrator deletion review
description: Administrator confirmation for resource deletion, portable HTTP binding removal and provider group mapping reset.
---

# Files

- [Review contracts](./domain/review.ts) — Validates operation, target, progress and matching receipt for each reviewed action.
- [Binding batch](./domain/binding-batch.ts) — Validates workspace-only reviews, checks the proposed edit summary and correlates saved receipts.
- [Consequences](./BindingConsequences.svelte) — Displays deletion effects in standalone reviews and workspace configuration.
- [Review client](./infrastructure/client.ts) — Private same-origin preparation, inspection and decisions.
- [Review composition](./create-review-state.ts) — Wires HTTP and browser decision markers.
- [Review state](./review-state.svelte.ts) — Pinned review target, decision deadline, duplicate submission protection and read-only recovery.
- [Review](./DeletionReview.svelte) — Displays the reviewed identity, consequences and available controls.
- [Workspace dialog](./DeletionModal.svelte) — In-place review with navigation protection during submission.
- [Dialog state](./deletion-modal-state.svelte.ts) — Seeds the workspace review from preparation and reports verified completion.
- [Client tests](./client.test.ts) — Validated requests, target binding and receipt isolation.
- [Dialog tests](./deletion-modal.dom.test.ts) — Dismissal, navigation and lost decisions.
- [Review tests](./deletion-review.dom.test.ts) — Explicit decisions, privacy and page lifecycle.
- [State tests](./review-state.test.ts) — Expiry, interrupted decisions and late responses.
