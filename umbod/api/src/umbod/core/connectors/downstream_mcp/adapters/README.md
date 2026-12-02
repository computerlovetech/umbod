---
type: Software Module
title: "Downstream MCP adapters"
description: "Integration adapters for downstream MCP discovery, identity and personal providers."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [Outbound MCP client](../../../../infrastructure/mcp_client/README.md) — Shared and personal session composition.
- [fastmcp/](./fastmcp/README.md) — Shared FastMCP integration and explicit OAuth storage adapters.
- [icon_discovery.py](./icon_discovery.py) — Probe favicon enrichment.
- [identity.py](./identity.py) — Accepted claim translation.
- [personal_oauth/](./personal_oauth/README.md) — Personal OAuth provider.
- [personal_runtime/](./personal_runtime/README.md) — Personal MCP transport.
- [settings.py](./settings.py) — Configuration translation.
- [tool_mapping.py](./tool_mapping.py) — SDK tool projection.
