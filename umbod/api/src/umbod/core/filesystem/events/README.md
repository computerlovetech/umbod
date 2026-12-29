---
type: Software Module
title: "Filesystem event replay"
description: "Authorized replay of file changes and direct directory membership."
---

# Files

- [declarations.py](./declarations.py) — Define watched-node criteria, public file and directory payloads, and stable file resource URIs.
- [models.py](./models.py) — Journal occurrences and the four supported filesystem change kinds.
- [removal.py](./removal.py) — Former child lineage and surviving access policies for removal checks.
- [service.py](./service.py) — Replay checks for current access to watched nodes and affected children.
- [cursor.py](./cursor.py) — Preserve the original caller, node and change-kind binding for filesystem cursors.

# Related links

- [Event polling](../../messaging/README.md) — Shared pagination and opaque cursor handling across providers.
- [Event store](../stores/events.py) — Watermark and bounded reads from the unpruned journal, which grows with filesystem mutations.
