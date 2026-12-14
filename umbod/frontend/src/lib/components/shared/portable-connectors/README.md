---
type: Software Module
title: Portable connector setup presentation
description: Host-independent presentation for a Portable connector setup review.
---

# Files

- [Proposal](./HttpSetupProposal.svelte) — Shows connector identity, revision and a service verification warning for proposals with HTTP targets.
- [Status](./HttpSetupStatus.svelte) — Announces progress and outcomes with optional caller-provided recovery.
- [Configuration fields](./PortableConfigurationFields.svelte) — Controlled nonsecret text and choice inputs shared by HTTP setup and the administration wizard.
- [Configuration draft](./configuration-draft.ts) — Validates declared fields and preserves exact values, including the distinction between omission and an empty string.
- [Destination fields](./PortableHttpDestinationFields.svelte) — Shared origin and authentication selection for browser setup and administration editing.
- [Token fields](./PortableHttpTokenFields.svelte) — Pairs fixed header mappings with masked inputs and renders bearer entry for unmapped destinations.
- [View contracts](./http-setup-presentation.ts) — Nonsecret view data and safe status copy.
- [DOM test](./http-setup-presentation.dom.test.ts) — Standalone review and status rendering without workspace wiring.
