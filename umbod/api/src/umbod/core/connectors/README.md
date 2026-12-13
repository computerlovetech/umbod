---
type: Software Module
title: Connector domains
description: Native, portable, OpenAPI and downstream MCP connector coordination.
---

# Shared execution

- [HTTP authorization](./http_authorization.py) — Trusted anonymous and bearer values, strict token grammar, and outbound Authorization header application.
- [Setup](./setup.py) — Common review lifetime, receipt and safe failure types.
- [Downstream setup records](./downstream_setup_schema.py) — Stored reviews and key lookups shared by both connector setup operations.

# Connector kinds

- [Native](./native/) — SDK plugin configuration and capability contracts.
- [Portable](./portable/README.md) — Sandboxed execution of pinned single-file SDK connectors.
- [OpenAPI](./openapi/README.md) — Specification import, catalogue and execution coordination.
- [Downstream MCP](./downstream_mcp/README.md) — Shared and personal connection lifecycle, authorization and inventories.
