---
type: Software Module
title: Connector REST delivery
description: Connector administration and personal connection REST boundaries.
---

# Connector kinds

- [Native](./native/) — Native setup and configuration contracts.
- [Configuration](./configuration.py) — Registers portable snapshot reads and atomic saves, native and downstream settings routes, and separate form checks.
- [Configuration contract](./configuration_contract.py) — Scalar settings, conditional revisions and the downstream-only metadata envelope for atomic configuration saves.
- [Configuration dependencies](./configuration_dependencies.py) — Opens a downstream probe only for downstream saves and checks portable administrator access before reading settings.
- [Inventory](./inventory.py) — Lists independent connector sections or reads one connector by kind and raw ID.
- [Publication](./publication_routes.py) — Publishes or withdraws a connector by kind and ID without changing activation or access.
- [Capabilities](./capabilities.py) — Reads selected tools, prompts, resources, descriptions and opt-in exposure policies and applies partial changes across connector kinds.
- [Capability catalogue](./capability_catalog.py) — Composes request-scoped catalogue and settings readers.
- [Review shell](./review_shell.py) — Verifies human workspace identities, checks browser navigation and serves the standalone shell for eligible reviews.
- [Deletion reviews](./deletion_reviews.py) — Prepare workspace deletion reviews, serve the private browser shell, inspect status and record administrator decisions.
- [Connector proposals](./proposals.py) — Private proposal decisions, the personal OAuth browser review shell and corrections for shared downstream updates.
- [Native setup](./native/setup_routes.py) — Filters native review settings and validates credential-sensitive approvals.
- [Portable](./portable/README.md) — Configuration and revision management of portable handoffs.
- [Downstream MCP](./downstream_mcp/README.md) — Shared connector administration and personal authorization delivery.
