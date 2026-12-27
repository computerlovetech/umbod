---
type: Software Module
title: Connector domains
description: Managed SDK and downstream MCP connector coordination.
---

# Shared execution

- [Configuration submission](./configuration_submission.py) — Runs preparation, validation and commit once in order, preserving failures and cancellation.

- [Uploaded files](./uploaded_file.py) — Validates decoded file bytes, metadata, size and media signatures for managed tools.
- [HTTP authorization](./http_authorization.py) — Trusted anonymous and bearer values, strict token grammar, and outbound Authorization header application.
- [Proposal identity](./proposals.py) — Resolves a proposal ID to exactly one connector kind without loading settings.
- [Setup](./setup.py) — Common review lifetime, receipt and safe failure types.
- [Setup queries](./setup_queries.py) — In-session proposal lookup, retention cleanup and key reservation checks across connector kinds.
- [Downstream setup records](./downstream_setup_schema.py) — Stored downstream reviews and registrations.

# Connector kinds

- [SDK](./sdk/README.md) — Offline draft validation, sandboxed capabilities and managed connectors.
- [Downstream MCP](./downstream_mcp/README.md) — Shared and personal connection lifecycle, authorization and inventories.
