---
type: Software Module
title: Activity reporting
description: Shared query and result models for personal activity reports over canonical telemetry.
---

# Files

- [Public API](./__init__.py) — Imports for consumers of the reporting contracts.
- [Selection](./selection.py) — Owner isolation, UTC windows, and exact fact filters.
- [Projection](./projection.py) — Owner-scoped operation and metric snapshots with a receipt watermark.
- [Pagination](./pagination.py) — Resource-specific ordering and search, snapshot scope and signed continuation positions.
- [Usage query](./usage_query.py) — Selection-aware token accounting across request facts and metric streams.
- [Measures](./measures.py) — Coverage and token summaries over disjoint request observations.
