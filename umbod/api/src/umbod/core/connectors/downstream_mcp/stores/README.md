---
type: Software Module
title: "Downstream MCP persistence"
description: "Neutral encrypted stores, atomic lifecycle mutations and credential-free personal discovery snapshots."
---

# Files

- [__init__.py](./__init__.py) — Public store exports.
- [personal/](./personal/README.md) — Owner connections, OAuth state, tool policies and runtime credentials.
- [factory.py](./factory.py) — Application-scoped store bundle composition.
- [ports.py](./ports.py) — Shared connector persistence contracts.
- [schema.py](./schema.py) — Definition, credential, connection and catalogue tables.
- [definitions.py](./definitions.py) — Connector definition persistence.
- [credentials.py](./credentials.py) — Encrypted shared credentials.
- [catalogs.py](./catalogs.py) — Shared tool catalogue persistence.
- [health.py](./health.py) — Shared connector health.
- [discovery_generation.py](./discovery_generation.py) — Aggregate discovery revision tracking.
- [queries.py](./queries.py) — Neutral query helpers.
- [reads.py](./reads.py) — Shared persisted definition and catalogue reads.
