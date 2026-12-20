---
type: Software Module
title: Activity
description: Owner-scoped operation reports, conversations, usage and collection health.
---

# Files

- [collection.py](./collection.py) — Scoped archive windows, receipt state counts and processing lag.
- [reports.py](./reports.py) — Harness discovery, conversations, operation details and usage measures.
- [report_models.py](./report_models.py) — Safe activity result fields and missing measurements.
- [report_groups.py](./report_groups.py) — Scoped ranking keys and UTC day buckets.
- [relationships.py](./relationships.py) — Resolve authorized parents and related permission decisions.
- [report_snapshot.py](./report_snapshot.py) — Principal- and scope-bound snapshots and signed keyset paging.
- [ports.py](./ports.py) — Collection reader and provider contracts.
- [service.py](./service.py) — Apply capture mode and signal selection to collection reads.
