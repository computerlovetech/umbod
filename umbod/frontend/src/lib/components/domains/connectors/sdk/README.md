---
type: Software Module
title: SDK connector setup presentation
description: Host-independent presentation for an SDK connector setup review.
---

# Files

- [Proposal](./SdkSetupProposal.svelte) — Shows connector identity, revision and a service verification warning for proposals with HTTP targets.
- [Status](./SdkSetupStatus.svelte) — Announces progress and outcomes with optional caller-provided recovery.
- [Configuration fields](./SdkConfigurationFields.svelte) — Controlled scalar and choice inputs shared by the setup page, standalone review and administration wizard.
- [Configuration draft](./configuration-draft.ts) — Validates declared fields and preserves exact values, including the distinction between omission and an empty string.
- [HTTP target draft](./http-target-draft.svelte.ts) — Validates author requirements and clears fresh credentials across direct editing, setup and revision review.
- [Destination fields](./SdkHttpDestinationFields.svelte) — Shared origin and authentication selection for browser setup and administration editing.
- [Token fields](./SdkHttpTokenFields.svelte) — Renders header, bearer or OAuth2 Basic client credentials with endpoint and required scope checks.
- [Target views](./target-views.ts) — Checks each screen has exactly one registered view per supported target kind.
- [View contracts](./sdk-setup-presentation.ts) — Nonsecret view data and safe status copy.
- [DOM test](./sdk-setup-presentation.dom.test.ts) — Standalone review and status rendering without workspace wiring.
