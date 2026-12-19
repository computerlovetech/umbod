---
type: Software Module
title: Portable connector setup presentation
description: Host-independent presentation for a Portable connector setup review.
---

# Files

- [Proposal](./PortableSetupProposal.svelte) — Shows connector identity, revision and a service verification warning for proposals with HTTP targets.
- [Status](./PortableSetupStatus.svelte) — Announces progress and outcomes with optional caller-provided recovery.
- [Configuration fields](./PortableConfigurationFields.svelte) — Controlled nonsecret text and choice inputs shared by HTTP setup and the administration wizard.
- [Configuration draft](./configuration-draft.ts) — Validates declared fields and preserves exact values, including the distinction between omission and an empty string.
- [HTTP target draft](./http-target-draft.svelte.ts) — Validates author requirements and clears fresh credentials across direct editing, setup and revision review.
- [Destination fields](./PortableHttpDestinationFields.svelte) — Shared origin and authentication selection for browser setup and administration editing.
- [Token fields](./PortableHttpTokenFields.svelte) — Renders header, bearer or OAuth2 Basic client credentials with endpoint and required scope checks.
- [Target views](./target-views.ts) — Checks each screen has exactly one registered view per supported target kind.
- [View contracts](./portable-setup-presentation.ts) — Nonsecret view data and safe status copy.
- [DOM test](./portable-setup-presentation.dom.test.ts) — Standalone review and status rendering without workspace wiring.
