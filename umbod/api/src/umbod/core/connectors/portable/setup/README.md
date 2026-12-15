---
type: Software Module
title: Portable connector setup
description: Browser review of portable connector settings and HTTP target changes.
---

# Files

- [inspection.py](./inspection.py) — Inspects pinned fields, authentication requirements, OAuth scopes and token slots without reading saved values or credentials.
- [models.py](./models.py) — Secret-free preparation commands, review states and safe failures.
- [ports.py](./ports.py) — Session-bound access to versioned, protected HTTP target bindings.
- [schema.py](./schema.py) — Expiring proposals, idempotency records and terminal receipts.
- [service.py](./service.py) — Saves reviewed settings and bindings atomically and verifies saved receipts against the active revision, configuration and binding versions.
- [Binding store](../managed/http_authentication_store.py) — Encryption, change markers and discovery updates shared with Administration.
