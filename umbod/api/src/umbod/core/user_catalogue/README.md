---
type: Software Module
title: "User catalogue"
description: "Safe connector and capability projections for authenticated users."
---

# Files

- [__init__.py](./__init__.py) — Public module exports.
- [in_memory.py](./in_memory.py) — In-memory catalogue source.
- [models.py](./models.py) — User-facing catalogue data.
- [sdk.py](./sdk.py) — Groups eligible SDK capabilities by connector and applies caller grants.
- [ports.py](./ports.py) — Source and reader contracts.
- [read_state.py](./read_state.py) — Resolve direct and group evidence with activation, publication and personal connector permissions in a single read session.
- [service.py](./service.py) — Catalogue composition.
- [shared.py](./shared.py) — Index exact capability permissions and exposure evidence for one caller.
