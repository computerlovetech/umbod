---
type: Software Module
title: Portable connector administration contracts
description: Validated catalog, configuration, HTTP authentication, publication, tool policy, revision, and deletion operations for Portable connectors.
---

# Contracts and transport

- [Schemas](./domain/schemas.ts) — Submission summaries, configuration, pinned tool declarations, and live runtime state.
- [HTTP authentication schemas](./domain/http-authentication.ts) — Validates target metadata, binding versions, removals and complete write-only credential sets for setup and rotation.
- [HTTP setup fields](./domain/http-setup-fields.ts) — Declared HTTP proposals, browser approval fields and safe validation paths.
- [HTTP revision fields](./domain/http-revision.ts) — HTTP operations, binding actions and replacement credentials for revision review.
- [Setup handoff schemas](./domain/portable-setup.ts) — Protected reviews with nonsecret configuration suggestions, terminal outcomes and browser approvals.
- [Setup handoff port](./portable-setup-port.ts) — Review, approve and cancel one portable setup.
- [Setup handoff adapter](./portable-setup-route.ts) — Protected same-origin requests and redacted results.
- [Revision schemas](./domain/revision.ts) — Validates pinned review links, revision pairs, HTTP dependency reviews, credential-bearing apply requests, and acknowledgments.
- [Port](./port.ts) — Operations available to the portable connector administration workspace.
- [HTTP adapter](./http-route.ts) — Portable runtime and revision requests.
- [Binding reviews](./binding-reviews-route.ts) — Private preparation, decision and inspection for a complete configuration edit containing HTTP removals.
- [Configuration adapter](../connector-configuration-api.ts) — Reads and saves one configuration snapshot including HTTP authentication metadata and checks candidates.
- [Credential failures](./credential-failure.ts) — Restricts errors from configuration and revision writes to safe status, check failures and conflict details.
- [Inventory adapter](../connector-inventory-api.ts) — Shared collection and selected portable summary refresh.
- [Publication adapter](../connector-publication-api.ts) — Shared publication commands independent of revision-bound HTTP setup publication.
- [Capability adapter](../connector-capabilities-api.ts) — Selected portable tools and descriptions with revision-aware updates.
- [Route contract tests](./http-route.test.ts) — Endpoint paths and response validation for the portable connector adapter.
