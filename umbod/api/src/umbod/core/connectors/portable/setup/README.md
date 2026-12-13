---
type: Software Module
title: Portable connector setup
description: Browser review of portable connector settings and HTTP target changes.
---

# Files

- [inspection.py](./inspection.py) — Inspect pinned configuration fields and eligible HTTP targets without reading saved values or credentials.
- [models.py](./models.py) — Secret-free preparation commands, review states and safe failures.
- [ports.py](./ports.py) — Session-bound access to versioned, protected HTTP target bindings.
- [schema.py](./schema.py) — Expiring proposals, idempotency records and terminal receipts.
- [service.py](./service.py) — Validates proposals and atomically saves reviewed settings and target bindings with generation checks.
- [Binding store](../managed/http_authentication_store.py) — Encryption, change markers and discovery updates shared with Administration.
