---
type: Software Module
title: Skill grant administration
description: Administrator catalogue and exact stored skill grants for a registered group.
---

# Files

- [Schemas](./domain/schemas.ts) — Validate the metadata-only skill catalogue and exact grant mutations.
- [Port](./port.ts) — Load published skills and edit stored grants for an exact group instance.
- [HTTP adapter](./http-route.ts) — Capture the catalogue’s group instance and grant or revoke use through the shared PATCH.
- [HTTP adapter tests](./http-route.test.ts) — Exact group targeting, metadata-only reads, grant writes, and authorization errors.
- [In-memory adapter](./in-memory-skill-grants.test-support.ts) — Test support for catalogue reads and writes scoped to the group instance.
