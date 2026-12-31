---
type: Software Module
title: "Downstream MCP connectors"
description: "Shared and personal downstream MCP connector coordination."
---

# Files

- [config.py](./config.py) — Connector configuration encryption and approval settings.
- [personal/config.py](./personal/config.py) — Personal connection settings and runtime authentication requirements.
- [__init__.py](./__init__.py) — Public module exports.
- [adapters/](./adapters/README.md) — Protocol and configuration integration.
- [catalog/](./catalog/) — Shared capability projections and discovery commits that distinguish the probe’s own shared OAuth rotations from concurrent edits.
- [connection.py](./connection.py) — Shared connection integration.
- [discovery_evidence.py](./discovery_evidence.py) — Bounded diagnostic facts carried from failed probes and catalog validation.
- [endpoint_access.py](./endpoint_access.py) — Pre-registration access checks that distinguish anonymous initialization from OAuth evidence.
- [errors.py](./errors.py) — Connector failures.
- [management/](./management/) — Shared registration, discovery, publication readiness, creation compensation and grant-checked deletion with target override cleanup.
- [update.py](./management/update.py) — Shared connection saves merge metadata before probing once and replace the aggregate only at the captured generation.
- [Setup](./setup/README.md) — Shared connector edits, registration and owner-bound personal OAuth reviews.
- [setup_identity.py](./setup_identity.py) — Distinguishes the requesting MCP owner from the workspace administrator who decides a personal review.
- [Personal registration](./management/aggregate_unit_of_work.py) — Installs the OAuth policy and records the reviewed registration in one transaction.
- [models.py](./models.py) — Definitions and creation commands.
- [oauth/](./oauth/README.md) — Shared authorization and injected session boundaries.
- [permissions.py](./permissions.py) — Personal connector permission targets.
- [personal/](./personal/README.md) — Owner-scoped connections, OAuth workflows and private tool execution.
- [probe/](./probe/) — Shared discovery.
- [publishing/](./publishing/) — Namespace publication.
- [refresh](./refresh/README.md) — Scheduler-independent shared connector refresh, bounded batches, and catalog retention on probe failure.
- [runtime/](./runtime/) — Shared runtime resolution.
- [stores/](./stores/README.md) — Persistence, credential-free owner discovery and atomic discovery notifications.
- [Personal OAuth refresh](./stores/personal/oauth/refresh.py) — Refresh transitions atomically update owner availability and connector-wide events, including committed uncertainty.
- [user_catalogue.py](./user_catalogue.py) — User-facing catalogue projections.
