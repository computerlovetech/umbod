---
type: Software Module
title: MCP server compatibility
description: Per-server contributions to MCP discovery and guarded request handling.
---

# Files

- [__init__.py](./__init__.py) — Exports the compatibility plan, contributions and discovery middleware.
- [composition.py](./composition.py) — Validates contributions, extends guarded bindings and dispatches to precomposed handlers.
- [fastmcp.py](./fastmcp.py) — Applies public discovery aliases for the selected adapter while preserving native capabilities.
- [routing.py](./routing.py) — Classifies client hints and resolves static, legacy, family and default decisions per request.
- [openai/](./openai/README.md) — OpenAI protocol adaptations for MCP Events.
