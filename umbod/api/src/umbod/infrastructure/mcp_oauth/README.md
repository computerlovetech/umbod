---
type: Software Module
title: Shared MCP OAuth infrastructure
description: Shared connector discovery and OAuth service assembly for hosts that opt in.
---

# Files

- [personal_composition.py](./personal_composition.py) — Personal OAuth administration, caller-bound inventory and renewal service composition shared by REST and MCP.
- [session.py](./session.py) — Disposable connector-wide authorization and refresh sessions.

- [__init__.py](./__init__.py) — Public discovery and service assembly exports.
- [composition.py](./composition.py) — Host-supplied OAuth service assembly with the HTTPX2 backend.
- [discovery.py](./discovery.py) — Bounded OAuth metadata discovery over the shared HTTP port.
