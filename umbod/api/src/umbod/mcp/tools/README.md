---
type: Software Module
title: MCP tools
description: Shared tool registration and exposure for MCP servers.
---

# Registration and visibility

- [registry.py](./registry.py) — FastMCP tool and provider mounting.
- [registration.py](./registration.py) — Provider-scoped registration and observed tool execution.
- [observation.py](./observation.py) — Invocation observation.
- [errors.py](./errors.py) — MCP tool error handling.
- [exposure.py](./exposure.py) — Policy routing and direct visibility.
- [exposure_groups.py](./exposure_groups.py) — Caller groups applicable to provider policies.
- [internal.py](./internal.py) — Discovery and execution scoped to one registered owner, trusted source and visibility middleware.
- [Gateway](./gateway/README.md) — Shared exposure runtime, discovery, deferred execution and code mode.
