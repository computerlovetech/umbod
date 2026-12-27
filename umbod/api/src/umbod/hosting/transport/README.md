---
type: Software Module
title: "Listener transport"
description: "Shared HTTP listener supervision, socket binding and process shutdown."
---

# Files

- [listeners.py](./listeners.py) — Coordinates ASGI lifespans, listener readiness, sibling failures and shutdown signals.
- [sockets.py](./sockets.py) — Binds TCP sockets and formats listener errors independently of Local port selection.
- [shutdown.py](./shutdown.py) — Defines the process shutdown deadline without loading application composition.
