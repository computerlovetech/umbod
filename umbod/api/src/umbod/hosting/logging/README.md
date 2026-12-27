---
type: Software Module
title: "Hosting log configuration"
description: "Startup configuration for outbound HTTP and MCP SDK logging."
---

# Files

- [http.py](./http.py) — Configures warning promotion for outbound HTTP client loggers and returns their adapters.
- [mcp.py](./mcp.py) — Sets the session manager log level and registers HTTP, authentication, transport and session adapters.
