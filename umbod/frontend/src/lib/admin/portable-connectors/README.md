---
type: Software Module
title: Portable connector administration contracts
description: Validated catalog, configuration, publication, and tool policy operations for portable connectors.
---

# Contracts and transport

- [Schemas](./domain/schemas.ts) — Submission summaries, configuration, pinned tool declarations, and live runtime state.
- [Port](./port.ts) — Operations available to the portable connector administration workspace.
- [HTTP adapter](./http-route.ts) — Catalog, configuration, publication, activation, and invocation policy requests through the administration transport.
- [Route contract tests](./http-route.test.ts) — Endpoint paths and response validation for the portable connector adapter.
