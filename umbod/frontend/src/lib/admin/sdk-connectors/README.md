---
type: Software Module
title: SDK connector administration contracts
description: Validated catalog, configuration, HTTP authentication, publication, tool policy, revision, and deletion operations for SDK connectors.
---

# Contracts and transport

- [Schemas](./domain/schemas.ts) — Managed lifecycle, eligible actions, verified icon URLs, installation metadata, configuration, pinned tools and runtime state.
- [HTTP authentication schemas](./domain/http-authentication.ts) — Validates target metadata, binding versions, removals and complete write-only credential sets for setup and rotation.
- [HTTP setup fields](./domain/http-setup-fields.ts) — Declared HTTP proposals, browser approval fields and safe validation paths.
- [HTTP revision fields](./domain/http-revision.ts) — HTTP operations, binding actions and replacement credentials for revision review.
- [Setup handoff schemas](./domain/sdk-setup.ts) — Protected reviews with nonsecret configuration suggestions, terminal outcomes and browser approvals.
- [Setup handoff port](./sdk-setup-port.ts) — Review, approve and cancel one SDK setup.
- [Setup handoff adapter](./sdk-setup-route.ts) — Protected same-origin requests and redacted results.
- [Revision schemas](./domain/revision.ts) — Validates origin-specific revision access, pinned review links, exact pairs, HTTP reviews, apply requests and acknowledgments.
- [Port](./port.ts) — Operations available to the SDK connector administration workspace.
- [HTTP adapter](./http-route.ts) — SDK runtime and revision requests.
- [Binding reviews](./binding-reviews-route.ts) — Private preparation, decision and inspection for every workspace configuration save.
- [Configuration adapter](../connector-configuration-api.ts) — Reads the configuration snapshot, validates proposed settings offline and tests the saved connection on request.
- [Credential failures](./credential-failure.ts) — Restricts errors from configuration and revision writes to safe status, check failures and conflict details.
- [Inventory adapter](../connector-inventory-api.ts) — Shared collection and selected SDK summary refresh.
- [Publication adapter](../connector-publication-api.ts) — Shared publication commands independent of revision-bound HTTP setup publication.
- [Capability adapter](../connector-capabilities-api.ts) — Selected SDK capabilities and descriptions with revision-aware updates.
- [Route contract tests](./http-route.test.ts) — Endpoint paths and response validation for the SDK connector adapter.
