---
type: Software Module
title: "Group catalogue"
description: "Shared catalogue of exact group values and usage-checked registration lifecycle."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [models.py](./models.py) — Public group IDs, internal group instance identities, metadata, registration commands, and rejection outcomes.
- [ports.py](./ports.py) — Catalogue, instance lookup, usage, and transactional deletion policy contracts.
- [service.py](./service.py) — Idempotent registration, strict creation, metadata updates, and instance-bound deletion with usage and policy checks.
- [stores/](./stores/) — Catalogue persistence, durable group instance ID reservations, and connector, filesystem, and skill usage checks.
