---
type: Software Module
title: MCP server compatibility
description: Per-server contributions to MCP discovery and guarded request handling.
---

# Files

- [__init__.py](./__init__.py) — Exports the compatibility plan, contributions and discovery middleware.
- [composition.py](./composition.py) — Composes the request selector with capability aliases and guarded method adaptations.
- [fastmcp.py](./fastmcp.py) — Adds eligible discovery aliases without replacing native capabilities or inserting the Events alias for original discovery.
- [openai/](./openai/README.md) — OpenAI protocol adaptations for MCP Events.
