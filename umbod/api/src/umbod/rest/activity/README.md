---
type: Software Module
title: Activity REST
description: Personal and administrator operation reports, MCP requests and collection health.
---

# Files

- [deps.py](./deps.py) — Verified identity, owner resolution, and request-scoped Activity reader and clock providers.
- [models.py](./models.py) — Shared timestamp validation and collection filters.
- [report_routes.py](./report_routes.py) — Harnesses, summaries, operation and conversation resources.
- [report_models.py](./report_models.py) — Strict selection parameters, pages and detail responses.
- [mcp.py](./mcp.py) — Independent MCP request summaries over UTC windows.
- [routes.py](./routes.py) — Retained receipt diagnostics and activity router composition.
