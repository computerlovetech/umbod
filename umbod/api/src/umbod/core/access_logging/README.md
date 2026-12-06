---
type: Software Module
title: HTTP access logging
description: Server-independent access log contracts, transformation, and delivery adapters.
---

# Files

- [Models](models.py) — Bounded request observations and transformed access records.
- [Ports](ports.py) — Observation and output contracts independent of the serving stack.
- [Transformation](transformation.py) — Maps validated observations to records for an injected sink.
- [Adapter composition](adapters/__init__.py) — Connects enabled listeners to queued stdout delivery.
- [Queued delivery](adapters/queued.py) — Enqueues sanitized access observations through a signal, writes off the event loop, and counts delivery losses.
- [ASGI adapter](adapters/asgi.py) — Observes response start and disconnects without collecting request payloads.
- [Route metadata adapter](adapters/routing.py) — Resolves registered templates and explicit dispatch labels without logging actual paths.
- [Stdout adapter](adapters/stdout.py) — Emits the structured access record through Umbod’s JSON logging.
