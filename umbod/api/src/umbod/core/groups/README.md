---
type: Software Module
title: "Group catalogue"
description: "Shared catalogue of exact group values and usage-checked registration lifecycle."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [models.py](./models.py) — Public group IDs, internal group instance identities, metadata, registration commands, and rejection outcomes.
- [target.py](./target.py) — Group-instance administration policy and exact direct source resolution.
- [ports.py](./ports.py) — Catalogue, instance lookup, usage, and transactional deletion policy contracts.
- [service.py](./service.py) — Idempotent registration, strict creation, metadata updates, and in-session preparation and deletion bound to the reviewed group instance.
- [stores/composition.py](./stores/composition.py) — Bind live provider policy and all usage checks to an existing write transaction.
- [stores/](./stores/) — Catalogue persistence, durable group instance ID reservations, and connector, filesystem, and skill usage checks.
