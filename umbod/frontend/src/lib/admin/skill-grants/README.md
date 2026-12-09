---
type: Software Module
title: Skill grant administration
description: Read-only administrator projection of published skills and saved group assignments.
---

# Files

- [Schemas](./domain/schemas.ts) — Validate the group-specific, metadata-only skill projection.
- [Port](./port.ts) — Load published skills and assignment status for an exact Umbod group.
- [HTTP adapter](./http-route.ts) — Query skill grants through the shared administration transport.
- [HTTP adapter tests](./http-route.test.ts) — Exact group query encoding and metadata-only response enforcement.
