---
type: Software Module
title: "User catalogue REST"
description: "Authenticated read-only projections of shared and eligible personal capabilities."
---

# Files

- [__init__.py](./__init__.py) — Package exports.
- [caller.py](./caller.py) — Capture verified caller scope separately from personal identity and the opaque account key.
- [dependencies.py](./dependencies.py) — Request-scoped catalogue assembly and bounded credential-free owner discovery.
- [identity.py](./identity.py) — Opaque identity projection.
- [ports.py](./ports.py) — Lazy personal catalogue store supply contract.
- [projection.py](./projection.py) — Public naming and collision filtering using enforced, recipient and granting-group exposure choices.
- [store_supplier.py](./store_supplier.py) — Fresh personal stores over application-owned persistence.
- [routes.py](./routes.py) — GET `/api/me/connectors` for the caller’s authorized connector inventory.
