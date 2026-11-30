---
type: Software Module
title: Portable connector administration REST
description: Administrator inventory, configuration checks, publication, revision application, activation, invocation policy, and runtime diagnostics.
---

# REST interface

- [Canonical routes](./routes.py) — Exposes exact revision application, the active revision ID, unsaved validations, publication, tool configuration, and runtime diagnostics.

# Files
- [dependencies.py](./dependencies.py) — Administrator authorization and request-scoped catalog, readiness, and state composition.
- [models.py](./models.py) — Inventory, tool declarations, and mutation contracts without private submission provenance.
- [runtime.py](./runtime.py) — Owns the lazy bounded draft validator and offline runtime pools for the application lifespan.
