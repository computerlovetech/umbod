---
type: Software Module
title: "Filesystem event replay"
description: "Authorized polling of file changes and direct directory membership with client-held cursors."
---

# Files

- [models.py](./models.py) — Journal occurrences and the four supported filesystem change kinds.
- [service.py](./service.py) — Filesystem requests and the provider that checks current node access, child visibility and namespace access for removals.
- [cursor.py](./cursor.py) — Preserve the original caller, node and change-kind binding for filesystem cursors.

# Related links

- [Event polling](../../messaging/README.md) — Shared pagination and opaque cursor handling across providers.
- [Event store](../stores/events.py) — Watermark and bounded reads from the unpruned journal, which grows with filesystem mutations.
