---
type: Software Module
title: Portable connector drafts
description: Shared administrator drafts and immutable portable connector revisions.
---

# Files

- [service.py](./service.py) — Administrator draft discovery, immutable revision reads and saves, and bounded UTF-8 source validation.
- [models.py](./models.py) — Administrator principal, draft metadata, validation summary, exact source snapshot, and revision append outcomes.
- [ports.py](./ports.py) — Storage boundary for shared drafts and atomic head updates.
- [queries.py](./queries.py) — Shared draft selection, pagination, and revision metadata projection.
- [store.py](./store.py) — Backend-neutral durable store with optimistic head checks and revision attribution in serialized transactions.
- [schema.py](./schema.py) — Draft, revision, and attribution tables registered with application persistence readiness.
- [errors.py](./errors.py) — Source, access, and storage exceptions.
