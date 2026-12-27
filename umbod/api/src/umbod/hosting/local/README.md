---
type: Software Module
title: "Local hosting"
description: "Loopback services and browser access policy for packaged Local mode."
---

# Files

- [runtime.py](./runtime.py) — Sets up Local identity and durable state and runs REST and MCP together.
- [browser.py](./browser.py) — Checks browser origins for requests that can change Local state.
- [sockets.py](./sockets.py) — Reserves loopback sockets and allows fallback only for automatically selected ports.
