---
type: Software Module
title: Portable connector administration contracts
description: Validated catalog, configuration, publication, tool policy, revision, and deletion operations for Portable connectors.
---

# Contracts and transport

- [Schemas](./domain/schemas.ts) — Submission summaries, configuration, pinned tool declarations, and live runtime state.
- [Revision schemas](./domain/revision.ts) — Effective revision, candidate availability, exact review pair, typed contract changes, and apply acknowledgment.
- [Port](./port.ts) — Operations available to the portable connector administration workspace.
- [HTTP adapter](./http-route.ts) — Portable catalog, configuration, publication, tool settings, revision, and deletion requests through the administration transport.
- [Route contract tests](./http-route.test.ts) — Endpoint paths and response validation for the portable connector adapter.
