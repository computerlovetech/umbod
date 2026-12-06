---
type: Software Module
title: Portable connector administration REST
description: Administrator inventory, configuration checks, publication, revision review and application, activation, invocation policy, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Manages connector configuration and HTTP authentication, revision review and application, publication, and tool activation.

# Files
- [dependencies.py](./dependencies.py) — Administrator authorization, stable caller identity for revision routes, and request-scoped catalog, readiness, and state composition.
- [diagnostics.py](./diagnostics.py) — Reports unavailable post-save readiness checks without configuration data.
- [models.py](./models.py) — Inventory, tool declarations, revision reviews, and HTTP authentication metadata with write-only bearer tokens.
- [runtime.py](./runtime.py) — Owns the lazy bounded draft validator and offline runtime pools for the application lifespan.
