---
type: Software Module
title: Portable connector administration REST
description: Administrator inventory, configuration checks, publication, revision review and application, activation, invocation policy, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Exposes managed deletion, revision status, exact-pair review and application, unsaved validations, publication, tool configuration, and runtime diagnostics.

# Files
- [dependencies.py](./dependencies.py) — Administrator authorization, stable caller identity for revision routes, and request-scoped catalog, readiness, and state composition.
- [models.py](./models.py) — Inventory, tool declarations, and allowlisted revision review responses without submission provenance, source, or saved values.
- [runtime.py](./runtime.py) — Owns the lazy bounded draft validator and offline runtime pools for the application lifespan.
