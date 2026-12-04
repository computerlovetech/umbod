---
type: Software Module
title: Shared downstream MCP refresh
description: Finite operations for refreshing the shared downstream connector catalog.
---

# Files

- [Job](./job.py) — Admits and probes one connector, then applies health and catalog changes through the guarded commit port.
- [Batch](./batch.py) — Runs one pass over configured connector IDs with bounded fan-out.
- [Outcomes](./outcomes.py) — Distinguishes applied, obsolete and skipped attempts without exposing admissions or tool schemas.
- [Ports](./ports.py) — Narrow admission and atomic commit contracts satisfied by the connector unit of work.
- [Commit construction](../catalog/discovery_commit.py) — Shares the probe-to-commit mapping with manual rediscovery, which deletes the catalog on failure.
