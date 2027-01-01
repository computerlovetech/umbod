---
type: Software Module
title: "Local hosting"
description: "Listener and browser access policy for the Local launcher."
---

# Files

- [runtime.py](./runtime.py) — Isolates launcher settings, initializes a private root secret and runs REST and MCP together.
- [browser.py](./browser.py) — Checks browser origins for requests that can change Local state.
- [sockets.py](./sockets.py) — Reserves loopback sockets and allows fallback only for automatically selected ports.
