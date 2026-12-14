---
type: Software Module
title: HTTP access logging
description: Server-independent access log contracts, transformation, and delivery adapters.
---

# Files

- [Models](models.py) — Bounded request observations with request and trace identifiers captured before queue delivery.
- [Ports](ports.py) — Observation and output contracts independent of the serving stack.
- [Transformation](transformation.py) — Maps validated observations to records for an injected sink.
- [Adapter composition](adapters/__init__.py) — Connects enabled listeners to queued stdout delivery with AnyIO thread offload.
- [Queued delivery](adapters/queued.py) — Queues sanitized signal observations, delegates writes to an injected offload, and counts delivery losses.
- [ASGI adapter](adapters/asgi.py) — Observes response start and disconnects without collecting request payloads.
- [Route metadata adapter](adapters/routing.py) — Resolves registered templates and explicit dispatch labels without logging actual paths.
- [Stdout adapter](adapters/stdout.py) — Maps access observations to shared structured log records while preserving the dedicated access logger and delivery failures.
