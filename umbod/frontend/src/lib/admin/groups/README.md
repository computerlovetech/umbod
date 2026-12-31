---
type: Software Module
title: "Shared group catalogue"
description: "Exact group identities, central labels, descriptions and revision-aware catalogue adapters."
---

# Files

- [Deletion reviews](../../components/deletion-review/README.md) — Separate review lifecycle for deleting saved groups.
- [catalogue.test.ts](./catalogue.test.ts) — Catalogue and HTTP tests.
- [domain/](./domain/) — Group observation, creation, exact grant identifiers and metadata contracts.
- [http-route.ts](./http-route.ts) — Load the shared membership and permissions catalogue with immutable instance IDs and separate metadata revisions.
- [in-memory.ts](./in-memory.ts) — In-memory catalogue adapter.
- [port.ts](./port.ts) — Group creation, listing and revision-aware metadata changes.
