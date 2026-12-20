---
type: Software Module
title: Administrator operation catalog
description: Domain handlers and registration for discovery, inspection and changes.
---

# Files

- [revisions.py](./revisions.py) — Author-only managed portable revision status, offline comparison and exact revision application without HTTP targets.
- [__init__.py](./__init__.py) — Combines domain registrations into the three tool registries. Add new domains here, not in the dispatcher.
- [discovery.py](./discovery.py) — Connector and group inventory, permission targets, published skills, registry search, observed users and namespaces.
- [connectors.py](./connectors.py) — Configuration and publication handlers with readiness checks for native, downstream and portable connectors.
- [bindings.py](./bindings.py) — Adds pinned binding readiness and setup requirements to configuration reads. Registers version-bound removal as a direct, human-confirmed configuration change.
- [deletion.py](./deletion.py) — Direct, human-confirmed removal of downstream MCP and managed portable connectors.
- [downstream.py](./downstream.py) — Downstream connectivity, authentication and shared discovery.
- [exposure.py](./exposure.py) — Internal provider exposure and personal tool activation.
- [groups.py](./groups.py) — Membership-independent group metadata, grants and confirmed deletion.
- [namespaces.py](./namespaces.py) — Shared namespace creation, revision-checked replacement and confirmed deletion.

# Related modules

- [Registry](../registry.py) — Register a typed async handler with discover, inspect or change. Its request literal and return annotation define both schemas.
- [Services](../services.py) — Inject dependencies at composition. Handlers receive services, the current principal and a validated request.
