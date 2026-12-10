---
type: Software Module
title: Core administrator operations
description: Transport-neutral administrator discovery, inspection and changes.
---

# Files

- [__init__.py](./__init__.py) — Public core administrator contracts.
- [operations.py](./operations.py) — Authorized discovery, inspection, exact grant changes and other domain operations.
- [grant_assignments.py](./grant_assignments.py) — Exact stored group assignments and typed grant write outcomes.
- [group_grants.py](./group_grants.py) — Inspect stored grants and their group instance in one snapshot, and dispatch exact skill writes.
- [grant_policy_changes.py](./grant_policy_changes.py) — Authorize atomic connector changes and revision-checked namespace group access.
- [models.py](./models.py) — Validated user search and group permission patch contracts.
- [ports.py](./ports.py) — Dependencies for group, permission and identity directory operations, including exact grant reads and writes.
- [connector_inventory.py](./connector_inventory.py) — Connector inventory projection without credentials or upstream requests.
- [connector configuration models](./connector_configuration/models.py) — Capability configuration requests and state.
