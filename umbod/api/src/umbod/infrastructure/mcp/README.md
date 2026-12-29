---
type: Software Module
title: MCP infrastructure
description: Server protocol compatibility and downstream MCP sessions, endpoint checks, OAuth discovery and registry search.
---

# Files

- [client/](./client/README.md) — Low-level outbound MCP sessions and the FastMCP proxy bridge.
- [endpoint_access/](./endpoint_access/README.md) — Anonymous MCP initialization probe with deployment-configured destination checks.
- [oauth/](./oauth/README.md) — Shared MCP OAuth metadata discovery and host composition.
- [registry/](./registry/README.md) — Official MCP Registry search driver and composition.
- [server/](./server/README.md) — Protocol compatibility for individual MCP servers.
