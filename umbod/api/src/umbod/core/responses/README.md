---
type: Software Module
title: Tool response metadata
description: Immutable response guidance, schema-version-1 identity metadata, recovery contracts, and audience-separated extension boundaries.
---

# Files

- [Public API](__init__.py) — Exported metadata types and factory.
- [Models](models.py) — Immutable guidance, bounded recovery/notices, conservative retry validation, and closed audience-specific extension DTOs.
- [Factory](factory.py) — Metadata for completed work, handoffs awaiting human action and failures with request and server identity.

# Related links

- [ADR-014](../../../../../project/architecture-records/ADR-014-built-in-mcp-response-guidance.md) — Built-in and portable response guidance, metadata separation, extension visibility, and confirmation boundaries.
