---
type: Software Module
title: Installed SDK connectors
description: Operator-selected package data and managed revision ownership separate from shared draft authoring.
---

# Files

- [models.py](./models.py) — Selection keys, delivery outcomes, persisted origins, candidate receipts and reconciliation results.
- [ports.py](./ports.py) — Distribution reader boundary for declared source directories.
- [service.py](./service.py) — Reads explicit selections, validates bundles offline and fingerprints the delivery before reconciliation.
- [store.py](./store.py) — Serializes generation checks, initial submissions, candidate updates and withdrawals; consumes exact candidates during switches.
- [schema.py](./schema.py) — Database-wide generation fence and durable per-directory installation records.
- [queries.py](./queries.py) — Resolves managed origins and eligible draft IDs and verifies exact installed baseline or candidate reads.
