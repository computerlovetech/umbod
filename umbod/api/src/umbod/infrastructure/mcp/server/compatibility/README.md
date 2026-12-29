---
type: Software Module
title: MCP server compatibility
description: Per-server contributions to MCP discovery and guarded request handling.
---

# Files

- [__init__.py](./__init__.py) — Exports the compatibility plan, contributions and discovery middleware.
- [composition.py](./composition.py) — Checks for conflicting contributions and extends guarded method bindings.
- [fastmcp.py](./fastmcp.py) — Adds capability aliases to eligible initialization and discovery results.
- [openai/](./openai/README.md) — OpenAI protocol adaptations for MCP Events.
