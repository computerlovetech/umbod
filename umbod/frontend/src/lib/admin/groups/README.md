---
type: Software Module
title: "Shared group catalogue"
description: "Exact group identities, central labels, descriptions and revision-aware catalogue adapters."
---

# Files

- [Deletion reviews](../../components/deletion-review/README.md) — Separate review lifecycle for deleting saved groups.
- [catalogue.test.ts](./catalogue.test.ts) — Catalogue and HTTP tests.
- [domain/](./domain/) — Group observation and registration contracts.
- [http-route.ts](./http-route.ts) — Group registry HTTP adapter.
- [in-memory.ts](./in-memory.ts) — In-memory catalogue adapter.
- [port.ts](./port.ts) — Group registration, listing and revision-aware metadata changes.
