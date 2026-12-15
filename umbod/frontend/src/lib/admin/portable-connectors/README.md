---
type: Software Module
title: Portable connector administration contracts
description: Validated catalog, configuration, HTTP authentication, publication, tool policy, revision, and deletion operations for Portable connectors.
---

# Contracts and transport

- [Schemas](./domain/schemas.ts) — Submission summaries, configuration, pinned tool declarations, and live runtime state.
- [HTTP authentication schemas](./domain/http-authentication.ts) — Validates target metadata, named header mappings and complete write-only credential sets for setup and rotation.
- [Setup handoff schemas](./domain/http-setup.ts) — Protected reviews with nonsecret configuration suggestions, terminal outcomes and browser approvals.
- [Setup handoff port](./http-setup-port.ts) — Review, approve and cancel a single HTTP setup.
- [Setup handoff adapter](./http-setup-route.ts) — Protected same-origin requests and redacted results.
- [Revision schemas](./domain/revision.ts) — Validates revision pairs, HTTP dependency reviews, credential-bearing apply requests, and acknowledgments.
- [Port](./port.ts) — Operations available to the portable connector administration workspace.
- [HTTP adapter](./http-route.ts) — Portable catalog, configuration, HTTP authentication, publication, revision, and deletion requests through the administration transport.
- [Capability adapter](../connector-capabilities-api.ts) — Selected portable tools and descriptions with revision-aware updates.
- [Route contract tests](./http-route.test.ts) — Endpoint paths and response validation for the portable connector adapter.
