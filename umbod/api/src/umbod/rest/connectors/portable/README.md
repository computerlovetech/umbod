---
type: Software Module
title: Portable connector administration REST
description: Administrator inventory, configuration checks, publication, activation, invocation policy, and runtime diagnostics for portable connectors.
---

# REST interface

- [Canonical routes](./routes.py) — `/api/admin/connectors/portable` exposes unsaved validations, publication, shared tool configuration batches, and safe runtime diagnostics.

# Files
- [dependencies.py](./dependencies.py) — Administrator authorization and request-scoped catalog, readiness, and state composition.
- [models.py](./models.py) — Inventory, tool declarations, and mutation contracts without private submission provenance.
- [runtime.py](./runtime.py) — Lazily starts the bounded offline sandbox pool and closes it with the application lifespan.
