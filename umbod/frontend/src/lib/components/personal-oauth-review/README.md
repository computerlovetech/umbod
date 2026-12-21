---
type: Software Module
title: Personal OAuth review
description: Administrator review of personal MCP creation or policy replacement in the standalone browser or trusted App.
---

# Files

- [PersonalOAuthReview.svelte](./PersonalOAuthReview.svelte) — Compares saved and proposed settings, collects final confirmation and separates saved registration from OAuth readiness.
- [create-review-state.ts](./create-review-state.ts) — Wires one host’s review state to the private HTTP adapter.
- [domain/review.ts](./domain/review.ts) — Validates proposal identity, delivery mechanism, replacement guards, saved policy and approval input.
- [infrastructure/client.ts](./infrastructure/client.ts) — Private review reads, discovery, cancellation, creation and guarded replacement approval.
- [infrastructure/decision-markers.ts](./infrastructure/decision-markers.ts) — Retains uncertain decision targets across remounts without storing editable values.
- [review-form.svelte.ts](./review-form.svelte.ts) — Applies compatible prefill, protects locked replacement targets and resets confirmation on edits.
- [review-state.svelte.ts](./review-state.svelte.ts) — Handles expiry and limits uncertain decisions to status reads across remounts.
- [personal-review.dom.test.ts](./personal-review.dom.test.ts) — Exercises review decisions and recovery through the rendered form.
- [Standalone hosts](../standalone-setup/README.md) — Browser routing and trusted embedded handoffs.
