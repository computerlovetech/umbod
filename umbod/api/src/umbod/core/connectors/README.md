---
type: Software Module
title: Connector domains
description: Native, portable and downstream MCP connector coordination.
---

# Shared execution

- [Configuration submission](./configuration_submission.py) — Runs preparation, validation and commit once in order, preserving failures and cancellation.

- [HTTP authorization](./http_authorization.py) — Trusted anonymous and bearer values, strict token grammar, and outbound Authorization header application.
- [Proposal identity](./proposals.py) — Resolves a proposal ID to exactly one connector kind without loading settings.
- [Setup](./setup.py) — Common review lifetime, receipt and safe failure types.
- [Setup queries](./setup_queries.py) — In-session proposal lookup, retention cleanup and key reservation checks across connector kinds.
- [Downstream setup records](./downstream_setup_schema.py) — Stored downstream reviews and registrations.
- [Native setup records](./native_setup_schema.py) — Durable pending proposals, closed reviews and saved revisions.

# Connector kinds

- [Native](./native/registry/) — SDK plugin configuration and capability contracts.
- [Native setup](./native/setup/README.md) — Configuration review for installed connectors.
- [Portable](./portable/README.md) — Sandboxed execution of pinned single-file SDK connectors.
- [Downstream MCP](./downstream_mcp/README.md) — Shared and personal connection lifecycle, authorization and inventories.
