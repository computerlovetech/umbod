---
type: Software Module
title: Connector REST delivery
description: Connector administration and personal connection REST boundaries.
---

# Connector kinds

- [Configuration](./configuration.py) — Registers SDK snapshot reads, downstream settings routes, and separate form checks.
- [Configuration contract](./configuration_contract.py) — Scalar settings, conditional revisions and the downstream-only metadata envelope for atomic configuration saves.
- [Configuration dependencies](./configuration_dependencies.py) — Opens a downstream probe only for downstream saves and checks SDK administrator access before reading settings.
- [Inventory](./inventory.py) — Lists or reads connectors by kind and raw ID, including managed lifecycle, actions and approved icons.
- [Publication](./publication_routes.py) — Publishes or withdraws a connector by kind and ID without changing activation or access.
- [Capabilities](./capabilities.py) — Reads selected tools, prompts, resources, descriptions and opt-in exposure policies and applies partial changes across connector kinds.
- [Capability catalogue](./capability_catalog.py) — Composes request-scoped catalogue and settings readers.
- [Review shell](./review_shell.py) — Verifies human workspace identities, checks browser navigation and serves the standalone shell for eligible reviews.
- [Deletion reviews](./deletion_reviews.py) — Validate workspace connector deletion targets and register shared review routes.
- [Connector proposals](./proposals.py) — Private proposal decisions, the personal OAuth browser review shell and corrections for shared downstream updates.
- [SDK](./sdk/README.md) — Configuration and revision management of SDK handoffs.
- [Downstream MCP](./downstream_mcp/README.md) — Shared connector administration and personal authorization delivery.
